"""
One live tutoring call.

Deepgram Flux sends the learner's words while they are still speaking, a language model decides
what to say (or to keep quiet), and Deepgram Aura says it. Deciding here, instead of using a
packaged voice agent, is what lets the tutor wait through a thinking pause, cut in on a mistake,
and grade a question only when the learner is done with it.

Terms: a "turn" is the learner speaking until Flux hears them finish. A "cut-in" is the tutor
interrupting because the checker found a mistake.
"""
import asyncio
import json
import logging
import re
import time
from urllib.parse import urlencode

import httpx
import websockets

from config import settings
from core import budget, llm
from services.voice_service import UnifiedVoiceSession, VoiceSessionManager

logger = logging.getLogger(__name__)

LISTEN_URL = "wss://api.deepgram.com/v2/listen"
SPEAK_URL = "https://api.deepgram.com/v1/speak"
MIC_RATE, VOICE_RATE = 16000, 24000

THINKING_PAUSE = 4.5   # after choosing to wait, this much more quiet before the tutor speaks up
LONG_SILENCE = 15.0    # the learner says nothing after the tutor's turn: offer help once
GIVE_UP = 120.0        # nobody is there: hang up, listening costs money
CUT_IN_GRACE = 2.5     # people need a moment to stop talking when they are interrupted
WRAP_UP = 120.0        # tell the learner when this much time is left
TRANSCRIPT_MAX = 100_000

# Sounds and small words that show someone is listening, not that they want to speak.
FILLER = {"mm", "hmm", "mhm", "uh", "um", "huh", "yeah", "yes", "yep", "ok", "okay", "right", "oh", "ah", "sure",
          "i", "see", "got", "it", "hey", "hi", "hello", "cool", "nice"}
STOP = re.compile(r"\b(let me finish|stop|wait|hold on|hang on|one second)\b", re.I)
TWICE = re.compile(r"^(.{12,}?)\s*\1$", re.S)
SENTENCE = re.compile(r"(.+?[.!?…])(?:\s+|$)", re.S)
HOLD_ON = "Wait, hold on."


def _tool(name: str, description: str, **properties) -> dict:
    return {"type": "function", "name": name, "description": description, "strict": False,
            "parameters": {"type": "object", "properties": properties, "required": []}}


TOOLS = [
    _tool("start_review", "Start quizzing the learner on their saved questions.",
          just_saved={"type": "boolean", "description": "Only questions about what they saved in this call"},
          categories={"type": "array", "items": {"type": "string"}, "description": "Only these topics, if they named any"}),
    _tool("finish_question", "The current review question is done: grade it and get the next one.",
          help_given={"type": "string", "enum": ["none", "hint", "answer"]}),
    _tool("skip_question", "Leave the current review question ungraded and go to the next one."),
    _tool("stop_review", "The learner wants to stop the review and do something else."),
    _tool("save_notes", "Save what the learner said since the last save as notes with review questions.",
          include_explanation={"type": "boolean", "description": "Also save what you explained, if they ask for that"}),
    _tool("save_why_it_matters", "Save the learner's reason why their latest saved notes matter to them.",
          why={"type": "string"}),
    _tool("save_reflection", "Save what the learner just said as their evening reflection for today."),
    _tool("search_notes", "Search the learner's saved notes.", query={"type": "string"}),
    _tool("get_progress", "Get their numbers: reviews due, streak, how much they remember."),
    _tool("end_call", "Hang up after your goodbye."),
]


def keyterms(notes: list[str]) -> list[str]:
    """Longer words from the notes, so speech recognition gets the learner's vocabulary right."""
    words = re.findall(r"[A-Za-z][A-Za-z-]+", " ".join(notes))
    return list(dict.fromkeys(w for w in words if len(w) >= 9 or (w.isupper() and len(w) > 1)))[:40]


class TutorCall:
    """`send` gets JSON events for the page; `send_audio` gets 24 kHz mono 16-bit sound."""

    def __init__(self, manager: VoiceSessionManager, session: UnifiedVoiceSession, send, send_audio):
        self.manager, self.session, self.ai = manager, session, manager.openai
        self.send, self.send_audio = send, send_audio
        self.lines = session.lines           # [who, text]; who is learner, tutor or system
        self.memory: dict = {}               # what is remembered from earlier calls
        self.notes: list[str] = []
        self.found = ""                      # result of the last search, also used by the checker
        self.ready, self.closed = asyncio.Event(), asyncio.Event()
        self.background: set[asyncio.Task] = set()
        self.tools_running = asyncio.Lock()  # tools run one at a time and are never cut short
        self.listen_ws = self.http = None

        # What the learner is saying in this turn. Positions are word counts.
        self.words: list[str] = []
        self.turn = 0
        self.base = 0            # words already moved into `lines`
        self.checked = 0         # words the checker has seen
        self.in_turn = False
        self.carried = ""        # the last words before a cut-in, which the learner is continuing
        self.hush = False        # "let me finish": no cutting in until this turn ends
        self.last_word = time.monotonic()
        self.nudged = self.warned = False

        # What the tutor is saying.
        self.play_end = 0.0      # when the sound sent so far finishes playing
        self.was_speaking = False
        self.spoken: list[tuple[float, str]] = []
        self.tutor_line: list[str] | None = None
        self.speak_mark = 0      # the learner's word count when the tutor began to speak
        self.grace = 0.0
        self.reply_task: asyncio.Task | None = None
        self.hold_on = b""

        # The review question being discussed.
        self.question: dict | None = None
        self.answer: list[str] = []
        self.corrected = False
        self.helped = 0          # replies given on this question that did not finish it
        self.grades: set[asyncio.Task] = set()
        self.running = ""        # the tool at work right now

    # -- the call ---------------------------------------------------------------------------

    async def run(self) -> None:
        """Returns when the learner or the tutor hangs up, the time is over, or the connection is lost."""
        self.notes = await self.manager.recent_notes()
        self.memory = await self.manager.learner.recall()
        query = urlencode([
            ("model", settings.TUTOR_LISTEN_MODEL), ("encoding", "linear16"), ("sample_rate", MIC_RATE),
            ("eot_threshold", 0.7), ("eot_timeout_ms", 6000), *(("keyterm", k) for k in keyterms(self.notes)),
        ])
        auth = {"Authorization": f"Token {settings.DEEPGRAM_API_KEY}"}
        tasks: list[asyncio.Task] = []
        try:
            async with (
                httpx.AsyncClient(headers=auth, timeout=15) as self.http,
                websockets.connect(f"{LISTEN_URL}?{query}", additional_headers=auth,
                                   compression=None, close_timeout=3) as self.listen_ws,
            ):
                self.last_word = time.monotonic()
                self.ready.set()
                await self.send({"type": "ready", "session_id": self.session.session_id})
                tasks = [self._watch(self._listen()), self._watch(self._check_for_mistakes()),
                         self._watch(self._keep_time())]
                past = ("Offer to continue from the LAST CALL, naming the topic." if self.memory.get("last_call")
                        else "You have no memory of an earlier call, so do not mention one.")
                self._reply(f"The learner just joined. Greet them in a few words and ask what they feel like doing. {past} "
                            "If reviews are due, mention it.", may_wait=False)
                self._later(self._prepare_hold_on())
                await self.closed.wait()
        finally:
            self.closed.set()
            self._cancel_reply()
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await self._commit()  # hung up in the middle of a sentence
            # Let a grade or a save that is already under way finish.
            if self.background:
                await asyncio.wait(self.background, timeout=30)

    def hang_up(self) -> None:
        self.closed.set()

    async def hear(self, pcm: bytes) -> None:
        """Microphone sound from the page: 16 kHz mono 16-bit."""
        if self.ready.is_set() and not self.closed.is_set():
            try:
                await self.listen_ws.send(pcm)
            except websockets.ConnectionClosed:
                pass  # _listen reports it

    def _watch(self, work) -> asyncio.Task:
        """A part the call cannot do without: if it dies, end the call rather than half-work."""
        async def guarded():
            try:
                await work
            except asyncio.CancelledError:
                raise
            except Exception:
                if self.closed.is_set():
                    return  # hanging up closes the connection under it
                logger.exception("The voice call lost a part")
                await self.send({"type": "error", "code": "call_failed",
                                 "message": "The call broke off. Please start it again."})
                self.closed.set()
        return asyncio.create_task(guarded())

    def _later(self, work) -> asyncio.Task:
        task = asyncio.create_task(work)
        self.background.add(task)
        task.add_done_callback(self.background.discard)
        return task

    async def _keep_time(self) -> None:
        limit = settings.MAX_VOICE_SESSION_MINUTES * 60
        while True:
            await asyncio.sleep(0.2)
            now = time.monotonic()
            if self.was_speaking and not self.speaking:
                self.was_speaking = False
                await self.send({"type": "status", "state": "agent_done_speaking"})
            left = limit - (now - self.session.started_at)
            if left <= 0:
                return self.closed.set()
            idle = now - max(self.last_word, self.play_end)
            busy = self.in_turn or (self.reply_task and not self.reply_task.done())
            if busy:
                continue
            if idle > GIVE_UP:
                return self.closed.set()
            if left < WRAP_UP < limit and not self.warned and idle > 1:
                self.warned = True
                self._reply("Only two minutes of this call are left. Say so in a few words, then carry on.", False)
            elif idle > LONG_SILENCE and not self.nudged:
                self.nudged = True
                self._reply("The learner has said nothing for 15 seconds. In a few words, offer a hint or more time.",
                            False)

    # -- speaking ---------------------------------------------------------------------------

    @property
    def speaking(self) -> bool:
        return time.monotonic() < self.play_end

    async def _speech(self, text: str):
        """The text as sound, in pieces as it is made."""
        for attempt in range(3):
            started, odd = False, b""
            try:
                async with self.http.stream("POST", SPEAK_URL, params={
                    "model": settings.TUTOR_VOICE, "encoding": "linear16", "sample_rate": VOICE_RATE,
                    "container": "none",
                }, json={"text": text}) as r:
                    r.raise_for_status()
                    async for chunk in r.aiter_bytes(4800):
                        started = True
                        chunk = odd + chunk
                        whole = len(chunk) - len(chunk) % 2
                        odd = chunk[whole:]
                        yield chunk[:whole]
                return
            except httpx.TransportError:
                # Deepgram sometimes drops an idle connection. Retry unless part was already heard.
                if started or attempt == 2:
                    raise

    async def _prepare_hold_on(self) -> None:
        try:
            self.hold_on = b"".join([c async for c in self._speech(HOLD_ON)])
        except httpx.HTTPError:
            pass  # it is then made when needed

    async def _play(self, pcm: bytes) -> None:
        self.play_end = max(self.play_end, time.monotonic()) + len(pcm) / (2 * VOICE_RATE)
        self.was_speaking = True
        await self.send_audio(pcm)

    async def _say(self, text: str) -> None:
        # The model now and then writes the same sentence twice in a row.
        text = TWICE.sub(r"\1", text)
        if self.tutor_line is not None and self.spoken and self.spoken[-1][1] == text:
            return
        if self.tutor_line is None:
            self.tutor_line, self.spoken = ["tutor", ""], []
            self.lines.append(self.tutor_line)
            self.speak_mark = len(self.words)
        self.spoken.append((max(self.play_end, time.monotonic()), text))
        self.tutor_line[1] = " ".join(t for _, t in self.spoken)
        self.session.explained = f"{self.session.explained} {text}"[-20_000:]
        await self.send({"type": "transcript", "role": "agent", "text": text})
        if text == HOLD_ON and self.hold_on:
            await self._play(self.hold_on)
        else:
            async for chunk in self._speech(text):
                await self._play(chunk)

    async def _stop_speaking(self) -> None:
        """The learner took over: stop the sound, and remember only what they could have heard."""
        self._cancel_reply()
        now = time.monotonic()
        if self.tutor_line is not None and now < self.play_end:
            heard = " ".join(t for at, t in self.spoken if at <= now)
            self.tutor_line[1] = f"{heard} (cut off by the learner)"
        self.play_end, self.tutor_line, self.was_speaking = now, None, False
        await self.send({"type": "status", "state": "user_speaking"})  # the page drops the queued sound

    def _cancel_reply(self) -> None:
        if self.reply_task and not self.reply_task.done():
            self.reply_task.cancel()
        self.reply_task = None

    # -- thinking ---------------------------------------------------------------------------

    def _reply(self, happened: str, may_wait: bool = True) -> None:
        self._cancel_reply()
        self.reply_task = asyncio.create_task(self._think(happened, may_wait))

    def _situation(self) -> str:
        """What is true right now. Rebuilt for every reply, so nothing old lingers in the prompt."""
        s, ctx = self.session, self.session.user_context or {}
        parts = [f"It is {ctx.get('time_of_day', 'day')}. Reviews due: {ctx.get('due_count', 0)}."]
        if self.question:
            q = self.question
            parts.append(
                f"REVIEW question {q['question_number']} of {q['total_questions']}: {q['question_text']}\n"
                f"Expected answer (do not reveal before they tried): {q['answer']}"
                + (f"\nPossible hint: {q['mnemonic_hint']}" if q.get("mnemonic_hint") else "")
                + (f"\nThey mixed this up before (do not give it away): {q['mixup']}" if q.get("mixup") else "")
                + ("\nThey were already corrected on this question." if self.corrected else ""))
        elif self.memory:
            if self.memory["last_call"]:
                parts.append(f"LAST CALL (\"you\" is the learner): {self.memory['last_call']}")
            if self.memory["mixups"]:
                parts.append("MIXED UP BEFORE:\n" + "\n".join(f"- {m}" for m in self.memory["mixups"]))
        if self.running:
            parts.append(f"{self.running} is still at work. Its result comes by itself.")
        if self.found:
            parts.append(f"FOUND IN THEIR NOTES:\n{self.found}")
        if self.notes and not self.question:
            parts.append("THEIR LATEST NOTES:\n" + "\n".join(f"- {n}" for n in self.notes))
        return "\n\n".join(parts)

    def _history(self, last: int) -> str:
        return "\n".join(f"{who}: {text}" for who, text in self.lines[-last:])

    async def _think(self, happened: str, may_wait: bool) -> None:
        """Decide on the next move and make it. After a tool, decide again with its result."""
        used: set[str] = set()
        try:
            for _ in range(4):  # a tool result can lead to another tool, but not forever
                await self.send({"type": "status", "state": "thinking"})
                rule = "" if may_wait else " You must say something now, [wait] is not allowed."
                message = (f"WHAT IS GOING ON:\n{self._situation()}\n\n"
                           f"CALL SO FAR:\n{self._history(40) or '(just starting)'}\n\nJUST NOW: {happened}{rule}")
                self.tutor_line, buffer, tool = None, "", None
                async for piece in llm.stream_tutor(self.ai, message, self._tools(used)):
                    if piece[0] == "tool":
                        tool = piece[1:]
                        continue
                    buffer += piece[1]
                    if "[" in buffer:  # possibly [wait]: decide when it is complete
                        continue
                    while (m := SENTENCE.match(buffer)) and m.end() < len(buffer):
                        buffer = buffer[m.end():]
                        await self._say(m.group(1).strip())
                wait = "[wait]" in buffer
                rest = buffer.replace("[wait]", "").strip()
                if rest:
                    await self._say(rest)
                elif wait and may_wait and not tool:
                    await asyncio.sleep(THINKING_PAUSE)
                    happened = ("The learner has now been quiet for about five seconds. If they seem unsure, give a "
                                "small nudge; otherwise react to what they said and move on.")
                    may_wait = False
                    continue
                spoke = self.tutor_line is not None
                if tool and tool[0] == "finish_question" and (refusal := self._too_early(tool[1])):
                    if spoke:  # that was the help they needed; now it is their turn
                        self.helped += 1
                        return
                    happened, may_wait = refusal, False
                    used.add(tool[0])
                    continue
                if not tool:
                    if self.question and self.answer and spoke:
                        self.helped += 1
                    return
                used.add(tool[0])
                # A tool that has started must finish even if the learner starts talking.
                happened = await asyncio.shield(self._later(self._use_tool(*tool)))
                may_wait = False
                if self.closed.is_set():
                    return
        except asyncio.CancelledError:
            raise
        except budget.BudgetExceeded as e:
            await self.send({"type": "error", "code": "budget_exceeded", "message": str(e)})
            self.closed.set()
        except Exception as e:
            logger.warning("The tutor could not reply: %s: %s", type(e).__name__, e)
            await self.send({"type": "notice", "message": "The tutor lost its words for a moment. Please say that again."})

    # -- tools ------------------------------------------------------------------------------

    def _tools(self, used: set[str]) -> list[dict]:
        """Only what makes sense now, and nothing twice in one go."""
        if not any(speaker == "learner" for speaker, _ in self.lines):
            return []  # nobody has asked for anything yet
        review = {"finish_question", "skip_question", "stop_review"}
        off = used | ({"start_review", "save_notes", "save_why_it_matters", "save_reflection"} if self.question else review)
        return [t for t in TOOLS if t["name"] not in off and t["name"] != self.running]

    def _too_early(self, arguments: str) -> str | None:
        """Nobody is graded as "helped" before they got help and had another go."""
        try:
            help_given = json.loads(arguments or "{}").get("help_given")
        except (json.JSONDecodeError, AttributeError):
            help_given = None
        if help_given in ("hint", "answer") and not self.helped and not self.corrected:
            return ("The learner needs help before this question can be finished. Give a small hint now and let them "
                    "try again. If they asked to be told the answer, explain it now.")
        return None

    async def _use_tool(self, name: str, arguments: str) -> str:
        """Run a tool; the returned text tells the tutor what came of it."""
        async with self.tools_running:
            try:
                args = json.loads(arguments or "{}")
            except json.JSONDecodeError:
                args = {}
            logger.info("Tutor uses %s", name)
            self.running = name
            try:
                outcome = await self._tool(name, args if isinstance(args, dict) else {})
            except Exception:
                logger.exception("Tool %s failed", name)
                outcome = f"{name} failed. Tell the learner briefly that it did not work."
            finally:
                self.running = ""
            self.lines.append(["system", outcome.split("\n")[0][:300]])
            return outcome

    async def _call(self, function: str, args: dict | None = None) -> dict:
        """Run one of the manager's functions and show the result on the page."""
        result = json.loads(await self.manager.handle_function_call(self.session, function, args or {}))
        await self.send({"type": "function_result", "name": function, "result": result})
        return result

    async def _tool(self, name: str, args: dict) -> str:
        s = self.session
        if name == "start_review":
            if args.get("categories"):
                r = await self._call("start_focus_review", {"categories": args["categories"]})
            else:
                r = await self._call("start_review_session", {"recent_only": bool(args.get("just_saved"))})
            if not r.get("first_question"):
                return f"No review started. {r.get('message') or r.get('error', '')}"
            await self._set_question(r["first_question"])
            return f"The review has started with {r['due_count']} questions. Ask the first one now."
        if name in ("finish_question", "skip_question", "stop_review") and not self.question:
            return "There is no review question open. Just carry on talking."
        if name == "finish_question":
            help_given = args.get("help_given") if args.get("help_given") in ("hint", "answer") else "none"
            if self.corrected and help_given == "none":
                help_given = "hint"
            # Grading takes seconds, so the call moves on meanwhile.
            grade = self._later(self._grade({
                "question_id": self.question["question_id"], "help_given": help_given,
                "user_answer": " ".join(self.answer).strip() or "I don't know",
            }))
            self.grades.add(grade)
            grade.add_done_callback(self.grades.discard)
            return await self._after_question(await self._call("next_question"), "")
        if name == "skip_question":
            return await self._after_question(await self._call("next_question"), "Skipped, it stays due. ")
        if name == "stop_review":
            s.review_queue, s.review_index, s.active_workflow = [], 0, None
            s.review_awaiting_answer, s.review_current_question_id = False, None
            await self._set_question(None)
            await self.send({"type": "function_result", "name": "stop_review", "result": {"done": True}})
            await self._wait_for_grades()
            return (f"The review is stopped. They got {s.review_correct} of {s.reviewed_count} right, the rest stays "
                    "due. Say so in a few words and ask what they would like next.")
        if name == "save_notes":
            r = await self._call("finish_capture", {"include_explanation": args.get("include_explanation")})
            if r.get("error"):
                return f"Nothing was saved: {r['error']}"
            self.notes = await self.manager.recent_notes()
            return (f"Saved. Facts: {r['facts_count']}, new questions: {r['questions_count']}, already known: "
                    f"{r['already_known']}. {r.get('message') or ''} Say so in a few words.")
        if name == "save_why_it_matters":
            r = await self._call("save_why_it_matters",
                                 {"capture_id": s.last_capture_id or "", "why_it_matters": str(args.get("why", ""))})
            return "Saved why it matters." if r.get("saved") else "That could not be saved; save notes first."
        if name == "save_reflection":
            r = await self._call("submit_reflection", {"content": s.transcript_buffer.strip()})
            return "The reflection was not saved, nothing was said yet." if r.get("error") else "Reflection saved."
        if name == "search_notes":
            r = await self._call("search_knowledge", {"query": str(args.get("query", ""))[:500]})
            if not r.get("has_answer"):
                self.found = ""
                return "Their notes have nothing on this. Say so, and help from what you know."
            self.found = "\n".join(x["content"] for x in r["sources"])[:4000]
            return "Found something in their notes, see FOUND IN THEIR NOTES. Use it now."
        if name == "get_progress":
            r = await self._call("get_user_context")
            return (f"Due: {r['due_count']}. Streak: {r['streak_days']} days. Remembered in the last 30 days: "
                    f"{r['retention_rate']:.0f} percent. Reviewed today: {r['reviews_today']}.")
        if name == "end_call":
            await asyncio.sleep(max(0.0, self.play_end - time.monotonic()) + 0.4)
            self.closed.set()
            return "The call has ended."
        return f"There is no tool called {name}."

    async def _grade(self, args: dict) -> None:
        r = await self._call("grade_answer", args)
        if r.get("error") or r.get("not_saved"):
            await self.send({"type": "notice", "message": "That answer couldn't be saved, so the question stays due."})

    async def _wait_for_grades(self) -> None:
        if self.grades:
            await asyncio.wait(self.grades, timeout=8)

    async def _after_question(self, r: dict, before: str) -> str:
        if r.get("error"):
            return f"That did not work: {r['error']}"
        if self.session.user_context:
            self.session.user_context["due_count"] = max(0, self.session.user_context.get("due_count", 0) - 1)
        if r.get("done"):
            await self._set_question(None)
            await self._wait_for_grades()
            return (f"{before}That was the last question. They got {self.session.review_correct} of "
                    f"{self.session.reviewed_count} right. Tell them, and ask what is next.")
        await self._set_question(r)
        return f"{before}The next question is open. Ask it now, without commenting on the last one again."

    async def _set_question(self, question: dict | None) -> None:
        self.answer, self.corrected, self.helped, self.found = [], False, 0, ""
        if question:
            qid = question["question_id"]
            question = {**question, "answer": await self.manager.expected_answer(qid),
                        "mixup": await self.manager.learner.mixup_on(qid)}
        self.question = question

    # -- catching mistakes ------------------------------------------------------------------

    async def _check_for_mistakes(self) -> None:
        """Watch the learner's words while they speak, and cut in on a clear mistake."""
        while True:
            await asyncio.sleep(0.1)
            count = len(self.words)
            new = count - max(self.checked, self.base)
            quiet = time.monotonic() - self.last_word > 0.6
            if not self.in_turn or self.speaking or (new < 6 and not (new >= 3 and quiet)):
                continue
            self.checked, base, turn = count, self.base, self.turn
            # The newest word is often still changing ("enter" becomes "energy").
            saying = " ".join([self.carried, *self.words[base:count if quiet else count - 1]]).strip()
            notes = self.found or "\n".join(self.notes)
            if self.question:
                notes = f"Question: {self.question['question_text']}\nAnswer: {self.question['answer']}"
            try:
                verdict = await llm.check_for_mistake(self.ai, notes[:8000], self._history(6), saying)
            except Exception as e:  # already logged; the tutor still corrects after the turn
                logger.warning("Mistake check failed: %s", type(e).__name__)
                await asyncio.sleep(1)
                continue
            current = self.in_turn and turn == self.turn and base == self.base
            if verdict.wrong and verdict.correction and current and not self.speaking and not self.hush:
                await self._cut_in(verdict.quote, verdict.correction)

    async def _cut_in(self, quote: str, correction: str) -> None:
        self._cancel_reply()
        said = await self._commit(mistaken=True)
        self.carried = " ".join(said.split()[-5:])
        self.corrected = True
        self.session.corrections.append(f"They said: {quote} | Corrected to: {correction}")
        self.tutor_line = None
        self.grace = time.monotonic() + CUT_IN_GRACE

        async def speak():
            try:
                await self._say(HOLD_ON)
                await self._say(f"{correction} Carry on from there.")
            except httpx.HTTPError as e:
                logger.warning("Could not speak the correction: %s", type(e).__name__)
        self.reply_task = asyncio.create_task(speak())

    # -- listening --------------------------------------------------------------------------

    async def _listen(self) -> None:
        async for raw in self.listen_ws:
            event = json.loads(raw)
            if event.get("type") == "TurnInfo":
                await self._heard(event)
            elif event.get("type") == "Error":
                raise RuntimeError(f"Deepgram: {str(event)[:300]}")
        raise RuntimeError("Deepgram closed the connection")

    async def _commit(self, mistaken: bool = False) -> str:
        """Move what the learner said since last time into the conversation."""
        text = " ".join(self.words[self.base:])
        self.base = len(self.words)
        if not text:
            return ""
        self.lines.append(["learner", text])
        s = self.session
        if self.question:
            self.answer.append(text)
        elif not mistaken and len(s.transcript_buffer) < TRANSCRIPT_MAX:
            s.transcript_buffer += f" {text}"  # may be saved as notes, so never what was wrong
        await self.send({"type": "transcript", "role": "user", "text": text})
        return text

    async def _heard(self, e: dict) -> None:
        event, words = e.get("event"), e.get("transcript", "").split()
        ended = event == "EndOfTurn"
        if not words:
            return
        if words != self.words or not self.in_turn:
            self.last_word = time.monotonic()
        if event == "StartOfTurn" or not self.in_turn:
            self.in_turn, self.turn = True, e.get("turn_index", self.turn + 1)
            self.base = self.checked = self.speak_mark = 0
            if not self.speaking:
                await self.send({"type": "status", "state": "user_speaking"})
        self.words, self.nudged = words, False
        if fresh := words[self.base:]:
            await self.send({"type": "partial", "text": " ".join(fresh)})

        over = words[max(self.speak_mark, self.base):]
        real = [w for w in over if re.sub(r"\W", "", w).lower() not in FILLER]
        if self.speaking:
            stop = bool(STOP.search(" ".join(over)))
            self.hush |= stop
            if stop or (len(real) >= 2 and time.monotonic() > self.grace):
                await self._stop_speaking()
        elif real and not ended:
            self._cancel_reply()  # they carried on while the tutor was about to speak
        if not ended:
            return

        self.in_turn = False
        during = self.speaking or time.monotonic() < self.grace  # the tail of a sentence the tutor cut into
        text = await self._commit()
        self.words, self.base, self.checked, self.speak_mark = [], 0, 0, 0
        asked_for_floor, self.hush, self.carried = self.hush, False, ""
        if not text or during:
            return
        if asked_for_floor:
            self._reply("The learner asked you to stop or wait, and then paused.")
        elif time.monotonic() - self.last_word > 3:
            self._reply("The learner trailed off without finishing and has been quiet for several seconds.", False)
        else:
            # Whoever asks something is waiting for the answer, not thinking.
            self._reply("The learner paused.", may_wait=not text.rstrip().endswith("?"))
