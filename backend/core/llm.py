"""
OpenAI LLM client wrapper.
Handles all LLM calls with structured outputs using Pydantic models.
Models come from config: LLM_MODEL_FAST for questions/technique, LLM_MODEL_MAIN for everything else.
"""
import json
import logging
from pathlib import Path
from openai import AsyncOpenAI

from config import settings
from models.capture_models import ExtractedFacts, GeneratedQuestions, TechniqueSelection
from models.review_models import AnswerEvaluation
from models.loci_models import LociWalkthrough
from models.teach_models import TeachPlan, TeachAnswerEvaluation

logger = logging.getLogger(__name__)

PROMPTS_DIR = Path(__file__).parent.parent / "prompts"


# The extraction prompt asks for at most this many facts, but a prompt is a request,
# not a guarantee — a prompt-injected input can push the model far past it (observed:
# 42 facts from one capture). Enforce it in code so a single capture can never
# amplify into unbounded rows, embeddings and question-generation cost.
MAX_FACTS_PER_CAPTURE = 7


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

    response = await client.responses.parse(
        model=settings.LLM_MODEL_MAIN,
        instructions=system_prompt,
        input=user_message,
        text_format=ExtractedFacts,
        **_sampling(0.3),
        max_output_tokens=2000,
    )
    parsed = response.output_parsed
    if parsed and len(parsed.facts) > MAX_FACTS_PER_CAPTURE:
        logger.warning(
            "Extraction returned %d facts, truncating to %d",
            len(parsed.facts), MAX_FACTS_PER_CAPTURE,
        )
        parsed.facts = parsed.facts[:MAX_FACTS_PER_CAPTURE]
    return parsed


async def generate_questions(client: AsyncOpenAI, facts: list[dict]) -> GeneratedQuestions:
    """
    Generate review questions from extracted facts.
    Returns GeneratedQuestions with list of question objects.
    """
    system_prompt = _load_prompt("question_generation.txt")
    user_message = json.dumps(facts, indent=2)

    response = await client.responses.parse(
        model=settings.LLM_MODEL_FAST,
        instructions=system_prompt,
        input=user_message,
        text_format=GeneratedQuestions,
        **_sampling(0.5),
        max_output_tokens=2000,
    )
    return response.output_parsed


async def select_technique(client: AsyncOpenAI, facts: list[dict]) -> TechniqueSelection:
    """
    Select optimal memory technique for the given facts.
    Returns TechniqueSelection with technique name and instructions.
    """
    system_prompt = _load_prompt("technique_selection.txt")
    user_message = json.dumps(facts, indent=2)

    response = await client.responses.parse(
        model=settings.LLM_MODEL_FAST,
        instructions=system_prompt,
        input=user_message,
        text_format=TechniqueSelection,
        **_sampling(0.2),
        max_output_tokens=500,
    )
    return response.output_parsed


async def evaluate_answer(
    client: AsyncOpenAI,
    question_text: str,
    expected_answer: str,
    user_answer: str,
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

    response = await client.responses.parse(
        model=settings.LLM_MODEL_MAIN,
        instructions=system_prompt,
        input=user_message,
        text_format=AnswerEvaluation,
        **_sampling(0.2),
        max_output_tokens=500,
    )
    return response.output_parsed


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

    response = await client.responses.parse(
        model=settings.LLM_MODEL_MAIN,
        instructions=system_prompt,
        input=user_message,
        text_format=LociWalkthrough,
        **_sampling(0.8),
        max_output_tokens=4000,
    )
    return response.output_parsed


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

    response = await client.responses.create(
        model=settings.LLM_MODEL_MAIN,
        instructions=system_prompt,
        input=user_message,
        **_sampling(0.6),
        max_output_tokens=400,
    )
    return response.output_text.strip()


async def generate_teach_plan(client: AsyncOpenAI, topic: str) -> TeachPlan:
    """
    Build a chunked teaching plan for a topic, each chunk ending in a recall question.
    Returns TeachPlan with 3-5 chunks.
    """
    system_prompt = _load_prompt("teach_plan_generation.txt")
    user_message = f"Topic to teach: <user_input>{topic}</user_input>"

    response = await client.responses.parse(
        model=settings.LLM_MODEL_MAIN,
        instructions=system_prompt,
        input=user_message,
        text_format=TeachPlan,
        **_sampling(0.5),
        max_output_tokens=4000,
    )
    plan = response.output_parsed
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

    response = await client.responses.parse(
        model=settings.LLM_MODEL_MAIN,
        instructions=system_prompt,
        input=user_message,
        text_format=TeachAnswerEvaluation,
        **_sampling(0.2),
        max_output_tokens=500,
    )
    return response.output_parsed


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
    response = await client.responses.create(
        model=settings.LLM_MODEL_MAIN,
        instructions=SEARCH_SYNTHESIS_PROMPT,
        input=user_message,
        **_sampling(0.3),
        max_output_tokens=1000,
    )
    answer_text = response.output_text
    if answer_text.strip() == "NO_RELEVANT_CONTEXT":
        return {
            "answer": "I don't have relevant information about that in your knowledge base.",
            "has_answer": False,
        }
    return {
        "answer": answer_text,
        "has_answer": True,
    }
