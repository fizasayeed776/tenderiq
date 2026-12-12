# TenderIQ

TenderIQ is an AI platform that reads RFP and tender documents, including scanned PDFs using OCR.<br>
It builds a compliance checklist and scores company fit using RAG over a capability library.<br>
Teams can draft proposal sections, receive escalating deadline reminders, and edit proposals together live.

## Features

- Account registration, login, and user profile.
- Separate team workspaces, invite-code joining, and shared team data.
- Capability library for company profiles, certificates, and past proposals, with semantic search.
- RFP upload with text extraction and OCR for scanned documents.
- Requirement extraction into a checklist with category and mandatory flag.
- Fit score for each requirement, with a reason and supporting evidence.
- Compliance status and notes for every requirement.
- Checklist export to CSV and proposal export to Word.
- Deadline reminders 7, 3, and 1 day before, and on the deadline day, with a live notification bell.
- AI-assisted proposal draft with six sections: Executive Summary; Understanding of Requirements; Technical Approach; Relevant Experience & Past Performance; Compliance Summary; Project Plan & Timeline.
- Live proposal room with presence, typing hints, and shared editing.

## Tech stack

| Area | Technology |
|---|---|
| API and authentication | Django REST Framework and JWT |
| Background jobs | Celery with Redis |
| Live collaboration | Django Channels over WebSockets |
| AI | Strands Agents; Gemini through its OpenAI-compatible API, plus Anthropic, OpenAI, and Amazon Bedrock |
| Retrieval | PostgreSQL with pgvector; Gemini embeddings can be enabled through an OpenAI-compatible embeddings API |
| Document processing | Tesseract OCR and PyMuPDF |
| Web client | React and Vite |
| Local development | Docker Compose |

## Quick start

1. Install and start Docker Desktop.
2. In PowerShell, from the project root, copy the example settings:

   ```powershell
   Copy-Item .env.example .env
   ```

3. Edit `.env`. Generate a unique Django secret key and replace `replace-me`, then configure the AI provider. For example:

   ```powershell
   python -c "import secrets; print(secrets.token_urlsafe(50))"
   ```

   Copy the generated value into `DJANGO_SECRET_KEY`. Debug mode is off, registration and admin are disabled,
   and `ALLOWED_HOSTS` is restricted to local Compose hosts in the demo configuration. For Gemini, set:

   ```dotenv
   LLM_PROVIDER=openai
   OPENAI_API_KEY=<your-Google-AI-Studio-key>
   OPENAI_BASE_URL=https://generativelanguage.googleapis.com/v1beta/openai/
   OPENAI_MODEL=<a-Gemini-chat-model-available-to-your-key>
   EMBEDDING_BACKEND=api
   EMBEDDING_MODEL=gemini-embedding-001
   ```

   `LLM_PROVIDER` selects the chat provider; use `openai` for Gemini's OpenAI-compatible endpoint. `OPENAI_API_KEY` holds the provider key, `OPENAI_BASE_URL` selects the compatible API endpoint, and `OPENAI_MODEL` names the chat model. `EMBEDDING_BACKEND=api` enables API embeddings and `EMBEDDING_MODEL` selects the embedding model. A free Google Gemini API key from Google AI Studio works, subject to Google's quotas.

   The `.env.example` also lists the supported Gemini endpoint and embedding settings. Without API embeddings, the app uses its built-in local hashing embeddings. Other configured chat providers are `anthropic` (`ANTHROPIC_API_KEY`, `ANTHROPIC_MODEL`) and `bedrock` (`BEDROCK_MODEL`, `AWS_REGION`). `openai` can also use OpenAI directly.

   The demo defaults to `ALLOW_REGISTRATION=false`; existing users can still sign in, and accounts can be created from the command line. The Django admin remains disabled unless `ENABLE_ADMIN=1` is explicitly set.

4. Build and start the services:

   ```powershell
   docker compose up --build
   ```

   The first build can take a long time on a slow connection because it downloads images and installs dependencies.
5. Open the frontend at [http://localhost:5173](http://localhost:5173) and the backend at [http://localhost:8000](http://localhost:8000).

Stop the services with `docker compose down`. For later runs, use `docker compose up -d`.

## Demo mode

The `.env.example` is configured for a local demo with `DJANGO_DEBUG=0`, registration disabled, the admin disabled,
and explicit local `ALLOWED_HOSTS`. Replace `DJANGO_SECRET_KEY=replace-me` with a fresh random value before starting;
Django refuses to start in non-debug mode with a development or placeholder key. To enable the admin intentionally,
set `ENABLE_ADMIN=1`; to enable sign-up, set `ALLOW_REGISTRATION=true`. The browsable API is available only in debug
mode; demo mode serves JSON responses only. Django does not serve the frontend's static files.

Library search defaults to a calibrated combined embedding/lexical relevance score of `0.60`;
`LIBRARY_MIN_SIMILARITY` can override it, and `LIBRARY_RELATIVE_SIMILARITY` defaults to `0.90` so returned passages
must also be close to the query's best match.
The existing 384-dimensional embeddings are retained; changing embedding dimensions would require re-indexing every
library passage.

## First use

1. Create an account and sign in, or ask your administrator for an account if registration is disabled. A new account starts with a private workspace; use an invite code to join an existing team's workspace.
2. Upload company profiles, certificates, and past proposals to the **Capability library**; wait for indexing to finish.
3. Upload an RFP, including a scanned PDF if needed.
4. Review the extracted checklist, fit scores, reasons, and evidence.
5. Set or confirm the submission deadline.
6. Draft the proposal and review all six sections.
7. Open the live proposal room in two browsers to see shared editing, presence, and typing hints.
8. Export the checklist or proposal; choose Word for the proposal document.

## Useful commands

Run these from the project root:

```powershell
docker compose ps
docker compose logs -f backend
docker compose logs -f worker
docker compose logs -f frontend
```

The optional manual LLM provider probe is at `backend/tools/llm_probe.py`. It makes live requests to the configured provider and is not part of Django's automated test suite.

Re-score an RFP after adding or changing capability documents:

```powershell
docker compose exec backend python manage.py shell
```

At the Django shell prompt:

```python
from tenders.tasks import rescore_rfp
rescore_rfp.delay(<RFP_ID>)
```

Create a user from the command line without putting a password in a command or this README:

```powershell
docker compose exec backend python manage.py shell
```

At the Django shell prompt:

```python
from getpass import getpass
from django.contrib.auth import get_user_model
get_user_model().objects.create_user(
    username=input("Username: "),
    password=getpass("Password: "),
)
```

Move a user to a new empty workspace, or join a uniquely named existing workspace:

```powershell
docker compose exec backend python manage.py move_user USERNAME
docker compose exec backend python manage.py move_user USERNAME --new-workspace "Company Team"
docker compose exec backend python manage.py move_user USERNAME --workspace "Existing Team"
```

The first migration creates a **Default workspace** for existing users and data. New sign-ups create their own workspace unless they provide a valid invite code. Workspace members share RFPs, capability documents, proposals, and reminders; different workspaces are isolated.

Back up and restore the PostgreSQL database using the database container's configured user and database:

```powershell
docker compose exec -T db sh -c 'pg_dump -U "$POSTGRES_USER" "$POSTGRES_DB"' > .\tenderiq-backup.sql
Get-Content -Raw .\tenderiq-backup.sql | docker compose exec -T db sh -c 'psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" "$POSTGRES_DB"'
```

These commands back up the database, not uploaded files in the media volume. Database dumps and uploaded-file backups contain user data; store them securely and never commit them.

## Troubleshooting

- **Port already in use:** another process may be using port 5173 or 8000. Stop that process or change the corresponding published port in `docker-compose.yml`.
- **RFP stays on Processing:** inspect `docker compose logs -f worker` and restart the worker with `docker compose restart worker`. If the job did not resume, reset and enqueue that RFP from the Django shell:

  ```python
  from tenders.models import Rfp
  from tenders.tasks import process_rfp
  rfp = Rfp.objects.get(pk=<RFP_ID>)
  rfp.status = "queued"
  rfp.save(update_fields=["status"])
  process_rfp.delay(rfp.pk)
  ```

- **AI returns 429 or 503:** wait and retry, or change `OPENAI_MODEL` to another model available to your provider and key. Free-tier quotas can be limited.
- **Model not found (404):** check the configured model name and choose a model supported by your provider.
- **Live room is offline:** confirm the backend is running and check `docker compose logs -f backend` for errors.

## Project structure

```text
backend/
  config/settings.py             Django, database, Channels, and Celery settings
  tenders/models.py               RFP, requirement, library, proposal, and notification models
  tenders/tasks.py                 Document processing, scoring, drafting, and reminders
  tenders/services/                OCR, analysis, RAG, LLM, and proposal drafting
  tenders/consumers.py             Live proposal WebSocket consumer
frontend/
  src/pages/                      Login, profile, library, RFP, and proposal screens
docker-compose.yml                Local services
.env.example                      Safe configuration variable names and placeholders
```

## Security notes

- Never commit `.env`, database dumps, or uploaded-document backups.
- If an API key leaks, revoke or rotate it with its provider.
- Uploaded documents are sent to the AI provider configured for the app. Use a paid or private AI plan for confidential client documents.
- Self-service registration is controlled by `ALLOW_REGISTRATION` and is enabled by default.

## Known limitations and next steps

- Password reset email is not implemented.
- The live room uses an in-memory Channels layer for a single backend process. Configure `CHANNEL_LAYER=redis` with `REDIS_URL` when scaling to multiple backend processes.
- Free AI plans have rate and usage limits.
- AI-generated proposal drafts must be reviewed by a human before sending to a client.

## Author

Fiza Saeed
