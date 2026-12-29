"""
OpenAI LLM client wrapper.
Handles all LLM calls with structured outputs using Pydantic models.
Models come from config: LLM_MODEL_FAST for writing questions, LLM_MODEL_MAIN for everything else.
"""
import asyncio
import hashlib
import json
import logging
import time
from pathlib import Path

import asyncpg
from openai import AsyncOpenAI

from config import settings
from core import budget
from models.capture_models import (
    ExtractedFacts, FactDecisions, GeneratedQuestions, QuestionReviews, TidyVerdict,
)
from models.review_models import AnswerEvaluation
from models.loci_models import LociWalkthrough
from models.teach_models import TeachPlan, TeachAnswerEvaluation
from models.voice_models import CallMemory, MistakeCheck

logger = logging.getLogger(__name__)

PROMPTS_DIR = Path(__file__).parent.parent / "prompts"


# The extraction prompt asks for at most this many facts, but a prompt is a request,
# not a guarantee — a prompt-injected input can push the model far past it (observed:
# 42 facts from one capture). Enforce it in code so a single capture can never
# amplify into unbounded rows, embeddings and question-generation cost.
MAX_FACTS_PER_CAPTURE = 7


class LLMError(RuntimeError):
    """The model answered, but not with anything usable (refusal or cut-off output)."""


# Set at startup. When present, every call is logged to llm_calls.
_log_pool: asyncpg.Pool | None = None
_log_tasks: set[asyncio.Task] = set()


def set_call_log(pool: asyncpg.Pool | None) -> None:
    global _log_pool
    _log_pool = pool


async def _write_call_log(pool: asyncpg.Pool, *row) -> None:
    try:
        async with pool.acquire() as conn:
            await conn.execute(
                """
                INSERT INTO llm_calls
                    (purpose, model, prompt_hash, input_tokens, output_tokens, latency_ms, error)
                VALUES ($1, $2, $3, $4, $5, $6, $7)
                """,
                *row,
            )
    except Exception as e:  # logging must never break the feature being logged
        logger.warning("Could not log AI call: %s", e)


def _log_call(purpose: str, model: str, prompt: str, started: float, usage, error: str | None) -> None:
    if usage:
        budget.add(budget.AI_TOKENS, (getattr(usage, "input_tokens", 0) or 0) + (getattr(usage, "output_tokens", 0) or 0))
    if _log_pool is None:
        return
    task = asyncio.create_task(_write_call_log(
        _log_pool, purpose, model,
        hashlib.sha256(prompt.encode()).hexdigest()[:12],
        getattr(usage, "input_tokens", None), getattr(usage, "output_tokens", None),
        int((time.monotonic() - started) * 1000), error,
    ))
    _log_tasks.add(task)  # keep a reference so the task is not garbage-collected
    task.add_done_callback(_log_tasks.discard)


def _sampling(temperature: float) -> dict:
    """
    Request options for reasoning effort and temperature.
    Current OpenAI models reject `temperature` with a 400 unless effort is "none".
    """
    options: dict = {"reasoning": {"effort": settings.LLM_REASONING_EFFORT}}
    if settings.LLM_REASONING_EFFORT == "none":
        options["temperature"] = temperature
    return options


def _load_prompt(filename: str) -> str:
    """Load a system prompt from the prompts directory."""
    return (PROMPTS_DIR / filename).read_text(encoding="utf-8").strip()


async def _call(
    client: AsyncOpenAI,
    purpose: str,
    prompt: str,
    user_message: str,
    temperature: float,
    max_tokens: int,
    schema=None,
    model: str | None = None,
):
    """
    One AI call. With `schema`, returns a validated instance of it; otherwise the text.
    Raises LLMError when the output is empty or was cut off.
    """
    await budget.check(budget.AI_TOKENS)
    model = model or settings.LLM_MODEL_MAIN
    options = dict(
        model=model, instructions=prompt, input=user_message,
        max_output_tokens=max_tokens, **_sampling(temperature),
    )
    started = time.monotonic()
    usage = error = None
    try:
        if schema is None:
            response = await client.responses.create(**options)
            result = response.output_text.strip()
        else:
            response = await client.responses.parse(text_format=schema, **options)
            result = response.output_parsed
        usage = getattr(response, "usage", None)
        if not result:
            raise LLMError(f"{purpose}: the model returned nothing usable")
        return result
    except Exception as e:
        error = f"{type(e).__name__}: {e}"[:500]
        raise
    finally:
        _log_call(purpose, model, prompt, started, usage, error)


async def extract_facts(client: AsyncOpenAI, raw_text: str, why_it_matters: str | None = None) -> ExtractedFacts:
    """
    Extract structured facts from raw text using LLM.
    Returns ExtractedFacts with topic and list of Fact objects.

    Uses the MAIN model deliberately. Extraction is the one call that reads raw
    untrusted user text, so it is the app's prompt-injection boundary: a weak model
    here writes fabricated "knowledge" into the permanent review queue. Re-check
    injection resistance (tests/live_model_check.py) whenever this model changes.
    """
    system_prompt = _load_prompt("extraction.txt")
    user_message = f"<user_input>\n{raw_text}\n</user_input>"
    if why_it_matters:
        user_message += f"\n\nContext (why this matters to me): <user_input>{why_it_matters}</user_input>"

    parsed = await _call(
        client, "extract_facts", system_prompt, user_message, 0.3, 2000, ExtractedFacts,
    )
    if len(parsed.facts) > MAX_FACTS_PER_CAPTURE:
        logger.warning(
            "Extraction returned %d facts, truncating to %d",
            len(parsed.facts), MAX_FACTS_PER_CAPTURE,
        )
        parsed.facts = parsed.facts[:MAX_FACTS_PER_CAPTURE]
    return parsed


async def compare_facts(
    client: AsyncOpenAI, new_facts: list[str], known_facts: list[str],
) -> FactDecisions:
    """
    Decide, for each new fact, whether it is new, already known, a correction of a
    known fact, or in conflict with one. Indexes refer to the two input lists.
    """
    user_message = (
        "KNOWN FACTS:\n"
        + "\n".join(f"{i}. <user_input>{f}</user_input>" for i, f in enumerate(known_facts))
        + "\n\nNEW FACTS:\n"
        + "\n".join(f"{i}. <user_input>{f}</user_input>" for i, f in enumerate(new_facts))
    )
    return await _call(
        client, "compare_facts", _load_prompt("fact_comparison.txt"), user_message,
        0.0, 1500, FactDecisions,
    )


async def judge_fact_pair(
    client: AsyncOpenAI, fact_a: str, source_a: str, fact_b: str, source_b: str,
) -> TidyVerdict:
    """Decide whether two stored facts duplicate or contradict each other."""
    user_message = (
        f"FACT A: <user_input>{fact_a}</user_input>\n"
        f"Original note for A: <user_input>{source_a}</user_input>\n\n"
        f"FACT B: <user_input>{fact_b}</user_input>\n"
        f"Original note for B: <user_input>{source_b}</user_input>"
    )
    return await _call(
        client, "judge_fact_pair", _load_prompt("memory_tidy.txt"), user_message,
        0.0, 300, TidyVerdict,
    )


async def generate_questions(
    client: AsyncOpenAI,
    facts: list[dict],
    max_questions: int = 5,
    categories: list[str] | None = None,
) -> GeneratedQuestions:
    """
    Generate review questions from extracted facts, each with its own memory hint.
    `categories` are the ones already in use, so new questions join them when they fit.
    """
    user_message = (
        f"Maximum questions: {max_questions}\n"
        f"Categories already in use: {', '.join(categories or []) or '(none)'}\n\n"
        f"FACTS:\n<user_input>{json.dumps(facts, indent=2)}</user_input>"
    )
    return await _call(
        client, "generate_questions", _load_prompt("question_generation.txt"), user_message,
        0.5, 4000, GeneratedQuestions, model=settings.LLM_MODEL_FAST,
    )


async def review_questions(client: AsyncOpenAI, items: list[dict]) -> QuestionReviews:
    """Second look at generated questions: keep, rewrite or drop each one."""
    return await _call(
        client, "review_questions", _load_prompt("question_review.txt"),
        f"<user_input>{json.dumps(items, indent=2)}</user_input>",
        0.0, 4000, QuestionReviews, model=settings.LLM_MODEL_FAST,
    )


async def evaluate_answer(
    client: AsyncOpenAI,
    question_text: str,
    expected_answer: str,
    user_answer: str,
    earlier_mixup: str | None = None,
) -> AnswerEvaluation:
    """
    Evaluate user's answer against expected answer.
    Returns AnswerEvaluation with score, feedback, and suggested rating.
    """
    system_prompt = _load_prompt("answer_evaluation.txt")
    user_message = (
        f"Question: {question_text}\n"
        f"Expected answer: {expected_answer}\n"
        f"User's answer: <user_input>{user_answer}</user_input>"
    )
    if earlier_mixup:
        user_message += f"\nEARLIER MIX-UP on this question: <user_input>{earlier_mixup}</user_input>"

    result = await _call(
        client, "evaluate_answer", system_prompt, user_message, 0.2, 500, AnswerEvaluation,
    )
    return result


async def generate_loci_walkthrough(
    client: AsyncOpenAI,
    items: list[str],
    palace_theme: str | None = None,
) -> LociWalkthrough:
    """
    Generate a Method of Loci walkthrough placing each item at a distinct location.
    Returns LociWalkthrough with introduction, per-item locations, and conclusion.
    """
    system_prompt = _load_prompt("loci_walkthrough_generation.txt")
    theme_line = palace_theme or "choose a familiar, everyday space"
    user_message = (
        f"Palace theme: <user_input>{theme_line}</user_input>\n"
        f"Items to memorize, in order:\n"
        + "\n".join(f"{i + 1}. <user_input>{item}</user_input>" for i, item in enumerate(items))
        + f"\n\nCreate exactly {len(items)} locations, one per item, in the given order."
    )

    result = await _call(
        client, "loci_walkthrough", system_prompt, user_message, 0.8, 4000, LociWalkthrough,
    )
    return result


async def evaluate_loci_recall(
    client: AsyncOpenAI,
    original_items: list[str],
    recalled_items: list[str],
    correct_count: int,
    total: int,
) -> str:
    """
    Generate encouraging feedback on a memory palace recall attempt.
    Returns plain feedback text.
    """
    system_prompt = _load_prompt("loci_recall_evaluation.txt")
    user_message = (
        f"Original items in order:\n"
        + "\n".join(f"{i + 1}. {item}" for i, item in enumerate(original_items))
        + f"\n\nUser's recalled items in order:\n"
        + ("\n".join(f"{i + 1}. <user_input>{item}</user_input>" for i, item in enumerate(recalled_items))
           or "(nothing recalled)")
        + f"\n\nScore: {correct_count} of {total} correct."
    )

    result = await _call(
        client, "loci_feedback", system_prompt, user_message, 0.6, 400,
    )
    return result


async def generate_teach_plan(client: AsyncOpenAI, topic: str) -> TeachPlan:
    """
    Build a chunked teaching plan for a topic, each chunk ending in a recall question.
    Returns TeachPlan with 3-5 chunks.
    """
    system_prompt = _load_prompt("teach_plan_generation.txt")
    user_message = f"Topic to teach: <user_input>{topic}</user_input>"

    plan = await _call(
        client, "teach_plan", system_prompt, user_message, 0.5, 4000, TeachPlan,
    )
    # Keep chunk_index and total_chunks internally consistent regardless of what the
    # model emitted — downstream code indexes chunks by position.
    for i, chunk in enumerate(plan.chunks):
        chunk.chunk_index = i
    plan.total_chunks = len(plan.chunks)
    return plan


async def evaluate_teach_answer(
    client: AsyncOpenAI,
    recall_question: str,
    chunk_content: str,
    user_answer: str,
) -> TeachAnswerEvaluation:
    """
    Evaluate a learner's answer to a teaching-session recall check.
    Returns TeachAnswerEvaluation with score and feedback.
    """
    system_prompt = _load_prompt("teach_answer_evaluation.txt")
    user_message = (
        f"Chunk content the learner just read:\n{chunk_content}\n\n"
        f"Recall question: {recall_question}\n"
        f"Learner's answer: <user_input>{user_answer}</user_input>"
    )

    result = await _call(
        client, "evaluate_teach_answer", system_prompt, user_message, 0.2, 500, TeachAnswerEvaluation,
    )
    return result


SEARCH_SYNTHESIS_PROMPT = """You are a personal knowledge assistant. The user is searching their own captured knowledge base.

You will be given CONTEXT — numbered excerpts from the user's previously captured knowledge — and a QUESTION.

Rules:
1. Answer ONLY based on the provided context. Do not add information from your training data.
2. Cite your sources using bracket notation [1], [2], etc. matching the context numbers.
3. If the context does not contain enough information to answer, say so clearly.
4. Be concise but complete. The user captured this knowledge — help them recall it.
5. If multiple context items are relevant, synthesize them into a coherent answer.
6. If the context is irrelevant to the question, respond with exactly: NO_RELEVANT_CONTEXT"""


async def synthesize_answer(
    client: AsyncOpenAI,
    query: str,
    context: str,
) -> dict:
    """
    Generate answer from retrieved context using the main model.
    Returns { answer: str, has_answer: bool }.
    """
    user_message = f"CONTEXT:\n{context}\n\nQUESTION: <user_input>{query}</user_input>"
    answer_text = await _call(
        client, "search_answer", SEARCH_SYNTHESIS_PROMPT, user_message, 0.3, 1000,
    )
    if answer_text.strip() == "NO_RELEVANT_CONTEXT":
        return {
            "answer": "I don't have relevant information about that in your knowledge base.",
            "has_answer": False,
        }
    return {
        "answer": answer_text,
        "has_answer": True,
    }


async def check_for_mistake(client: AsyncOpenAI, notes: str, history: str, saying: str) -> MistakeCheck:
    """Is the learner saying something false right now? Runs while they are still talking."""
    return await _call(
        client, "tutor_check", _load_prompt("tutor_checker.txt"),
        f"NOTES:\n{notes}\n\nCONVERSATION:\n{history}\n\n"
        f"LEARNER'S NEWEST WORDS:\n<user_input>{saying}</user_input>",
        0.0, 200, MistakeCheck,
    )


async def stream_tutor(client: AsyncOpenAI, message: str, tools: list[dict]):
    """The tutor's next move. Yields ("text", piece) while it is written, then ("tool", name, arguments)."""
    await budget.check(budget.AI_TOKENS)
    prompt, model = _load_prompt("tutor_voice.txt"), settings.LLM_MODEL_MAIN
    started = time.monotonic()
    usage = error = None
    try:
        stream = await client.responses.create(
            model=model, instructions=prompt, input=message, stream=True, max_output_tokens=300, **_sampling(0.6),
            **({"tools": tools, "parallel_tool_calls": False} if tools else {}),
        )
        async for event in stream:
            if event.type == "response.output_text.delta":
                yield "text", event.delta
            elif event.type == "response.output_item.done" and event.item.type == "function_call":
                yield "tool", event.item.name, event.item.arguments
            elif event.type == "response.completed":
                usage = event.response.usage
            elif event.type in ("response.failed", "error"):
                raise LLMError("tutor: the model failed part-way")
    except Exception as e:
        error = f"{type(e).__name__}: {e}"[:500]
        raise
    finally:
        _log_call("tutor", model, prompt, started, usage, error)


async def remember_call(client: AsyncOpenAI, call: str, corrected: list[str], known: list[str]) -> CallMemory:
    """What to keep from a finished voice call. Indexes refer to `known`."""
    return await _call(
        client, "remember_call", _load_prompt("call_memory.txt"),
        f"KNOWN MIX-UPS:\n<user_input>{chr(10).join(f'{i}. {k}' for i, k in enumerate(known)) or '(none)'}</user_input>\n\n"
        f"CORRECTED BY THE TUTOR:\n<user_input>{chr(10).join(corrected) or '(nothing)'}</user_input>\n\n"
        f"CALL:\n<user_input>{call}</user_input>",
        0.0, 900, CallMemory,
    )
