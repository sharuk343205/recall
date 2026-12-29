"""
ReCall MVP — FastAPI application entry point.
Handles app lifecycle, CORS, routing, and error handling.
"""
import asyncio
from contextlib import asynccontextmanager, suppress
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, PlainTextResponse
from openai import AsyncOpenAI
from starlette.requests import HTTPConnection
import logging

from config import settings
from db import create_db_pool, close_db_pool
from core import budget, llm
from core.auth import get_current_user
from core.fsrs_engine import load_scheduler
from core.push import load_vapid_keys
from migrate import run_migrations
from routers import captures, reviews, stats, knowledge, voice, questions
from routers import graph, loci, notifications, reflections, teach, voice_ws, gym, memory, learning
from services import background

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s"
)
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """
    Application lifespan manager.
    Sets up resources on startup and cleans up on shutdown.
    """
    # STARTUP
    logger.info("Starting ReCall API...")
    
    if settings.MIGRATE_ON_START:
        await run_migrations()

    # Create database connection pool
    app.state.db_pool = await create_db_pool()
    logger.info("Database pool created")
    
    # Initialize OpenAI client
    app.state.openai = AsyncOpenAI(api_key=settings.OPENAI_API_KEY)
    app.state.openai.responses  # loads 500 modules on first use: seconds on a small server, so not during a call
    logger.info("OpenAI client initialized")
    
    llm.set_call_log(app.state.db_pool)
    budget.start(app.state.db_pool)
    await load_vapid_keys(app.state.db_pool)

    # Scheduler with your saved target retention and personal parameters
    app.state.scheduler = await load_scheduler(app.state.db_pool)

    worker = asyncio.create_task(background.run(app)) if settings.BACKGROUND_JOBS else None

    yield

    # SHUTDOWN
    logger.info("Shutting down ReCall API...")
    if worker:
        worker.cancel()
        with suppress(asyncio.CancelledError):
            await worker
    llm.set_call_log(None)
    budget.start(None)
    await close_db_pool(app.state.db_pool)
    logger.info("Database pool closed")


# Create FastAPI app
app = FastAPI(
    title="ReCall API",
    description="AI-powered spaced repetition memory system",
    version="0.1.0",
    lifespan=lifespan,
    dependencies=[Depends(get_current_user)],
    # The list of everything the API can do is for the developer, not for visitors.
    **({"docs_url": None, "redoc_url": None, "openapi_url": None} if settings.online else {}),
)

class PasswordFirst:
    """
    Turn strangers away before their request is read. FastAPI's own check comes after the
    whole body is in memory, so without this a huge upload could crash a small server.
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["path"] != "/healthz":
            try:
                await get_current_user(HTTPConnection(scope))
            except HTTPException as e:
                refusal = JSONResponse(
                    {"detail": e.detail}, status_code=e.status_code, headers={"Connection": "close"})
                return await refusal(scope, receive, send)
        await self.app(scope, receive, send)


app.add_middleware(PasswordFirst)

# Added last, so it runs first: the web page must be able to read refusals too.
# CORS middleware (allow Next.js frontend)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.allowed_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# Global exception handler
@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    """
    Catch-all exception handler.
    Logs error and returns generic 500 response.
    """
    logger.error(
        f"Unhandled error: {exc}",
        extra={"path": request.url.path, "method": request.method},
        exc_info=True,
    )
    return JSONResponse(
        status_code=500,
        content={"error": "Internal server error"}
    )


@app.exception_handler(budget.BudgetExceeded)
async def budget_handler(request: Request, exc: budget.BudgetExceeded):
    return JSONResponse(status_code=429, content={"detail": str(exc)})


async def healthz(request: Request):
    return PlainTextResponse("ok")


# For the host's health check. Added this way it needs no key; it says nothing about the app.
app.add_route("/healthz", healthz)


# Root endpoint
@app.get("/")
async def root():
    """Health check endpoint."""
    return {"message": "ReCall API", "version": "0.1.0"}


# Mount routers
app.include_router(captures.router, prefix="/api/captures", tags=["captures"])
app.include_router(reviews.router, prefix="/api/reviews", tags=["reviews"])
app.include_router(stats.router, prefix="/api/stats", tags=["stats"])
app.include_router(knowledge.router, prefix="/api/knowledge", tags=["knowledge"])
app.include_router(voice.router, prefix="/api/voice", tags=["voice"])
app.include_router(questions.router, prefix="/api/questions", tags=["questions"])
app.include_router(graph.router, prefix="/api/graph", tags=["graph"])
app.include_router(loci.router, prefix="/api/loci", tags=["loci"])
app.include_router(notifications.router, prefix="/api/notifications", tags=["notifications"])
app.include_router(reflections.router, prefix="/api/reflections", tags=["reflections"])
app.include_router(teach.router, prefix="/api/teach", tags=["teach"])
app.include_router(gym.router, prefix="/api/gym", tags=["gym"])
app.include_router(memory.router, prefix="/api/memory", tags=["memory"])
app.include_router(learning.router, prefix="/api/learning", tags=["learning"])
app.include_router(voice_ws.router, prefix="/ws", tags=["voice-ws"])
