# TenderIQ

AI-powered bid and proposal platform. Upload an RFP (scanned PDFs are read with OCR), get a compliance
checklist, score your company's fit with RAG, draft proposal sections from past winning proposals,
get escalating deadline reminders and edit the proposal together in a live room.

**Stack:** Django + DRF (JWT) · Celery + Redis · Channels (WebSockets) · Strands Agents · RAG (pgvector) · OCR (Tesseract + PyMuPDF) · React (Vite) · Docker

## 1. Setup

1. Copy `.env.example` to `.env` and replace the local configuration placeholders for your setup.
2. Add your own AI provider settings and API key to `.env` if you want to enable AI features.
3. Install **Docker Desktop** and start it.
4. Open a terminal in this folder (where `docker-compose.yml` is) and run:

   ```
   docker compose up --build
   ```
5. Wait 2-5 minutes the first time (it downloads images and installs packages).
6. Open **http://localhost:5173**, click *Create an account*, and sign in.

Next time just run `docker compose up`. Stop with `Ctrl+C`.

## Security

Never commit `.env` or database backup/dump files. Keep real credentials in your local `.env`; publish only safe placeholders in `.env.example`.

## 2. Try the full flow (10 minutes)

1. **Capability library** -> upload 2-3 company documents (company profile, certifications, a past proposal).
   Choose type *Past winning proposal* for old proposals. Wait until the status says *Ready*.
2. Use **Test the search** on that page to check that the right passages come back.
3. **RFPs** -> *Upload RFP* (a normal or scanned PDF). Watch the progress, then open it.
4. Review the **compliance checklist**: fit scores, reasons, evidence, mark each item Compliant / Partial / Non-compliant.
5. Click **Draft proposal** -> opens the live proposal room. Open the same link in a second browser
   (with a second account) to see live editing, presence and typing hints.
6. **Export Word** to download the proposal as .docx.
7. Set a **deadline** within 7 days to see the reminder bell (reminders: 7, 3, 1 day before, and on the day).

## 3. Turn on the AI model (Strands Agents)

The app works without a key (rule-based extraction and keyword-style RAG scoring). For much better
requirement extraction, fit reasons and proposal text, edit `.env`:

```
LLM_PROVIDER=anthropic        # or openai / bedrock
ANTHROPIC_API_KEY=your-key
```

Then restart: `docker compose restart backend worker beat`

## 4. Suggested 5-day schedule

| Day | Goal | Where to look |
|-----|------|---------------|
| 1 | Run everything, create account, upload library docs, understand the flow | `docker-compose.yml`, `backend/tenders/models.py` |
| 2 | Test OCR + requirements with 3-4 real RFPs (including a scanned one) | `services/documents.py`, `services/analysis.py` |
| 3 | RAG + fit scoring: tune chunk size, try better embeddings, add AI key | `services/rag.py` |
| 4 | Proposal drafting + deadline reminders | `services/drafting.py`, `tasks.py` (`check_deadlines`) |
| 5 | Live room, UI polish, demo video, README | `consumers.py`, `frontend/src/pages/ProposalRoom.jsx` |

## 5. Troubleshooting

- **Port already in use** (5173, 8000): close the other app or change the port in `docker-compose.yml`.
- **Page blank right after start:** the frontend runs `npm install` first; wait for "ready in ..." in the logs.
- **RFP stuck on Queued:** check `docker compose logs worker`. The worker waits 15 seconds at start.
- **Status Failed:** the reason is shown on the RFP page. Scanned files need clear scans (200+ DPI).
- **Reset everything:** `docker compose down -v` (deletes the database and uploads).
- **Admin panel:** `docker compose exec backend python manage.py createsuperuser`, then open http://localhost:8000/admin

## 6. Project layout

```
backend/   Django API, Celery tasks, WebSocket consumer, AI services
frontend/  React app (Vite)
.env       settings and API keys
```

Notes: live editing is last-write-wins per section. The embedding model is a lightweight hashing model that
needs no download; replace `embed()` in `services/rag.py` for a stronger one.
