"""
Web API — wraps BankStatementAgent for the browser frontend and for
deployment on Render (or any ASGI host).

Endpoints:
  POST /api/analyze   multipart form: either `file` (pdf/csv/txt) or `text`
                       -> runs the full pipeline, returns a session_id + stats
  POST /api/chat       JSON {session_id, message}
                       -> runs one turn of the agent's tool-use chat loop
  GET  /api/health     liveness check for Render
  GET  /                serves the frontend (static/index.html)

Session state is kept in-memory (SESSIONS dict), keyed by a UUID handed back
to the frontend on /api/analyze and echoed on every /api/chat call. This is
fine for a single-instance demo deployment; it does NOT survive a process
restart or work correctly with more than one worker process (see README).
"""
import os
import tempfile
import uuid
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse
from pydantic import BaseModel

from agent import BankStatementAgent

app = FastAPI(title="FinSight API")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

SESSIONS: dict[str, BankStatementAgent] = {}
MAX_UPLOAD_BYTES = 8 * 1024 * 1024  # 8 MB
ALLOWED_EXTENSIONS = {".pdf", ".csv", ".txt"}

STATIC_DIR = Path(__file__).parent / "static"


class ChatRequest(BaseModel):
    session_id: str
    message: str


@app.get("/api/health")
def health():
    return {"status": "ok"}


@app.post("/api/analyze")
async def analyze(file: Optional[UploadFile] = File(None), text: Optional[str] = Form(None)):
    if not file and not text:
        raise HTTPException(400, "Provide either a file or text.")
    if file and text:
        raise HTTPException(400, "Provide either a file or text, not both.")

    if not os.environ.get("GROQ_API_KEY"):
        raise HTTPException(
            500,
            "GROQ_API_KEY is not set on the server. Get a free key at "
            "https://console.groq.com/keys and set it as an environment variable.",
        )

    try:
        agent = BankStatementAgent()
    except RuntimeError as exc:
        raise HTTPException(500, str(exc))

    try:
        if text:
            stats = agent.run_pipeline_text(text)
        else:
            ext = Path(file.filename or "").suffix.lower()
            if ext not in ALLOWED_EXTENSIONS:
                raise HTTPException(400, f"Unsupported file type '{ext}'. Use .pdf, .csv, or .txt")

            contents = await file.read()
            if len(contents) > MAX_UPLOAD_BYTES:
                raise HTTPException(400, "File too large (max 8MB).")

            with tempfile.NamedTemporaryFile(suffix=ext, delete=False) as tmp:
                tmp.write(contents)
                tmp_path = tmp.name
            try:
                stats = agent.run_pipeline(tmp_path)
            finally:
                os.unlink(tmp_path)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(500, f"Analysis failed: {exc}")

    session_id = str(uuid.uuid4())
    SESSIONS[session_id] = agent

    return {
        "session_id": session_id,
        "stats": stats,
        "transactions": [t.to_dict() for t in sorted(agent.transactions, key=lambda t: t.date)],
    }


@app.post("/api/chat")
def chat(req: ChatRequest):
    agent = SESSIONS.get(req.session_id)
    if agent is None:
        raise HTTPException(404, "Session not found or expired. Please analyze a statement again.")
    try:
        reply = agent.chat(req.message)
    except Exception as exc:
        raise HTTPException(500, f"Chat failed: {exc}")
    return {"reply": reply}


# Serve the frontend last, so /api/* routes above take priority.
if STATIC_DIR.exists():
    app.mount("/assets", StaticFiles(directory=str(STATIC_DIR)), name="assets")

    @app.get("/")
    def index():
        return FileResponse(str(STATIC_DIR / "index.html"))