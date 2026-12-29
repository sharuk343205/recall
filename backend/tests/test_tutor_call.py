"""
The rules of the conversation: when the tutor speaks, waits, cuts in and stops.
The voice and the models are faked; time is shortened where the rules allow it.
"""
import asyncio
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from models.voice_models import MistakeCheck
from services import tutor_call
from services.tutor_call import TutorCall, keyterms
from services.voice_service import UnifiedVoiceSession


class Desk:
    """A call on a table: feed it the learner's words, look at what the tutor does."""

    def __init__(self, monkeypatch):
        self.events, self.sound = [], []
        self.script, self.asked = [], []       # the model's next moves; what it was told
        self.verdict = MistakeCheck(wrong=False, quote="", correction="")
        self.seconds_per_sentence = 0.05
        manager = MagicMock()
        manager.recent_notes = AsyncMock(return_value=[])
        self.call = TutorCall(manager, UnifiedVoiceSession(), self._event, self._sound)

        async def stream(client, message, tools):
            self.asked.append(message)
            self.offered = {t["name"] for t in tools}
            for piece in self.script.pop(0) if self.script else [("text", "Okay.")]:
                await asyncio.sleep(0)
                yield piece

        async def check(client, notes, history, saying):
            self.checked = saying
            return self.verdict

        async def speech(text):
            yield b"\0\0" * int(24000 * self.seconds_per_sentence)

        monkeypatch.setattr(tutor_call.llm, "stream_tutor", stream)
        monkeypatch.setattr(tutor_call.llm, "check_for_mistake", check)
        self.call._speech = speech

    async def _event(self, e):
        self.events.append(e)

    async def _sound(self, pcm):
        self.sound.append(pcm)

    async def words(self, text, event="Update", turn=1):
        await self.call._heard({"event": event, "transcript": text, "turn_index": turn})

    def tutor(self):
        return [t for who, t in self.call.lines if who == "tutor"]


@pytest.fixture
def desk(monkeypatch):
    return Desk(monkeypatch)


async def test_answers_when_the_learner_is_done(desk):
    desk.script = [[("text", "Good point. What "), ("text", "happens next?")]]
    await desk.words("Plants make sugar from light", "StartOfTurn")
    await desk.words("Plants make sugar from light.", "EndOfTurn")
    await desk.call.reply_task
    assert desk.call.lines == [["learner", "Plants make sugar from light."], ["tutor", "Good point. What happens next?"]]
    assert "learner: Plants make sugar" in desk.asked[0] and desk.sound


async def test_waits_silently_then_speaks_up(desk, monkeypatch):
    monkeypatch.setattr(tutor_call, "THINKING_PAUSE", 0.05)
    desk.script = [[("text", "[wa"), ("text", "it]")], [("text", "Want a hint?")]]
    await desk.words("Plants make sugar.", "EndOfTurn")
    await asyncio.sleep(0.02)
    assert not desk.sound and not desk.tutor()  # silent: no "mm-hmm" either
    await desk.call.reply_task
    assert desk.tutor() == ["Want a hint?"] and "[wait] is not allowed" in desk.asked[1]


async def test_a_question_is_answered_without_waiting(desk):
    desk.script = [[("text", "It scatters.")]]
    await desk.words("Why is the sky blue?", "EndOfTurn")
    await desk.call.reply_task
    assert "[wait] is not allowed" in desk.asked[0] and desk.tutor() == ["It scatters."]


async def test_carrying_on_cancels_the_waiting_reply(desk):
    desk.script = [[("text", "[wait]")]]
    await desk.words("Plants make sugar.", "EndOfTurn")
    await asyncio.sleep(0.02)
    waiting = desk.call.reply_task
    await desk.words("And then they store", "StartOfTurn", turn=2)
    await asyncio.sleep(0)
    assert waiting.cancelled() or waiting.cancelling()


async def _speaking(desk):
    desk.seconds_per_sentence = 5
    desk.script = [[("text", "First part. Second part. Third part.")]]
    desk.call._reply("test")
    await desk.call.reply_task
    assert desk.call.speaking


async def test_small_sounds_do_not_stop_the_tutor_but_words_do(desk):
    await _speaking(desk)
    await desk.words("Yeah, okay, right", "StartOfTurn")
    assert desk.call.speaking
    await desk.words("Yeah, okay, right but why light")
    assert not desk.call.speaking
    assert desk.events[-1] == {"type": "status", "state": "user_speaking"}
    # Only what could be heard is remembered.
    assert desk.tutor() == ["First part. (cut off by the learner)"]


async def _checking(desk):
    task = asyncio.create_task(desk.call._check_for_mistakes())
    await asyncio.sleep(0.25)
    task.cancel()


async def test_cuts_in_on_a_mistake_and_does_not_save_it(desk):
    desk.verdict = MistakeCheck(wrong=True, quote="x", correction="It happens in the cytoplasm.")
    await desk.words("Glycolysis happens inside the mitochondria and it makes", "StartOfTurn")
    await _checking(desk)
    assert desk.checked == "Glycolysis happens inside the mitochondria and it"  # last word may still change
    assert desk.tutor() == ["Wait, hold on. It happens in the cytoplasm. Carry on from there."]
    assert desk.call.session.transcript_buffer == "" and desk.call.corrected
    # The rest of the sentence, spoken over the correction, gets no reply of its own.
    await desk.words("Glycolysis happens inside the mitochondria and it makes ATP.", "EndOfTurn")
    assert not desk.asked and desk.call.lines[-1] == ["learner", "ATP."]


async def test_let_me_finish_stops_the_tutor_and_the_checker(desk):
    await _speaking(desk)
    desk.verdict = MistakeCheck(wrong=True, quote="x", correction="No.")
    await desk.words("Let me finish", "StartOfTurn")
    assert not desk.call.speaking
    await desk.words("Let me finish the moon is made of cheese and so")
    await _checking(desk)
    assert len(desk.tutor()) == 1
    await desk.words("Let me finish the moon is made of cheese and so on.", "EndOfTurn")
    assert not desk.call.hush  # only for that turn


async def test_a_tool_finishes_even_if_the_learner_talks(desk):
    done = asyncio.Event()

    async def tool(name, args):
        await asyncio.sleep(0.05)
        done.set()
        return f"{name} is done."
    desk.call._tool = tool
    desk.script = [[("text", "Nice."), ("tool", "finish_question", "{}")]]
    await desk.words("It is the answer.", "EndOfTurn")
    await asyncio.sleep(0.03)
    desk.call.play_end = 0
    await desk.words("Oh and another thing", "StartOfTurn", turn=2)
    await asyncio.sleep(0.08)
    assert done.is_set() and ["system", "finish_question is done."] in desk.call.lines


async def test_answers_are_kept_apart_from_notes(desk):
    desk.call.question = {"question_id": "q", "question_text": "?", "answer": "a", "question_number": 1,
                          "total_questions": 1}
    await desk.words("I think it is Paris.", "EndOfTurn")
    assert desk.call.answer == ["I think it is Paris."] and desk.call.session.transcript_buffer == ""


def _open_question(desk):
    desk.call.question = {"question_id": "q", "question_text": "?", "answer": "a", "question_number": 1,
                          "total_questions": 1}
    desk.call._tool = AsyncMock(return_value="done.")


async def test_being_stuck_is_never_graded_before_a_hint(desk):
    _open_question(desk)
    finish = ("tool", "finish_question", '{"help_given": "hint"}')
    desk.script = [[finish], [("text", "Think of a tower.")]]
    await desk.words("Um, I'm stuck.", "EndOfTurn")
    await desk.call.reply_task
    desk.call._tool.assert_not_called()
    assert desk.tutor() == ["Think of a tower."] and "Give a small hint now" in desk.asked[1]
    # Now they had help and another try, so the question may be finished.
    desk.call.play_end = 0
    desk.script = [[("text", "Yes, Paris."), finish]]
    await desk.words("Oh, Paris then.", "EndOfTurn", turn=2)
    await desk.call.reply_task
    desk.call._tool.assert_called_once()


async def test_help_said_with_an_early_finish_counts_as_the_hint(desk):
    _open_question(desk)
    desk.script = [[("text", "Think of a tower."), ("tool", "finish_question", '{"help_given": "hint"}')]]
    await desk.words("No idea, sorry.", "EndOfTurn")
    await desk.call.reply_task
    desk.call._tool.assert_not_called()
    assert desk.call.helped == 1 and len(desk.asked) == 1


async def test_only_fitting_tools_are_offered_and_none_twice(desk):
    desk.call._tool = AsyncMock(return_value="done.")
    desk.script = [[("tool", "search_notes", "{}")], [("text", "Here.")]]
    await desk.words("What do I know about Rome?", "EndOfTurn")
    await desk.call.reply_task
    assert "search_notes" not in desk.offered and "finish_question" not in desk.offered
    _open_question(desk)
    assert {"finish_question", "stop_review"} <= {t["name"] for t in desk.call._tools(set())}
    assert "save_notes" not in {t["name"] for t in desk.call._tools(set())}


async def test_a_doubled_sentence_is_said_once(desk):
    desk.script = [[("text", "Why does it search first?Why does it search first?")]]
    await desk.words("Please quiz me.", "EndOfTurn")
    await desk.call.reply_task
    assert desk.tutor() == ["Why does it search first?"]


async def test_talking_during_a_save_does_not_save_again(desk):
    done = asyncio.Event()

    async def slow_save(name, args):
        await done.wait()
        return "Saved."

    desk.call._tool = slow_save
    desk.script = [[("text", "Let me save that."), ("tool", "save_notes", "{}")], [("text", "Sure.")]]
    await desk.words("Please save that for me.", "EndOfTurn")
    await asyncio.sleep(0.05)
    desk.call.play_end = 0
    await desk.words("Thanks, that is all.", "EndOfTurn", turn=2)
    await desk.call.reply_task
    assert "save_notes" not in desk.offered and "save_notes is still at work" in desk.asked[-1]
    done.set()
    await asyncio.sleep(0.01)
    assert desk.call.running == "" and ["system", "Saved."] in desk.call.lines


async def test_the_greeting_cannot_start_anything(desk):
    assert desk.call._tools(set()) == []
    desk.call.lines.append(["learner", "Please quiz me."])
    assert "start_review" in {t["name"] for t in desk.call._tools(set())}


async def test_a_failed_reply_does_not_end_the_call(desk, monkeypatch):
    async def broken(*args):
        raise RuntimeError("down")
        yield
    monkeypatch.setattr(tutor_call.llm, "stream_tutor", broken)
    await desk.words("Hello there my friend.", "EndOfTurn")
    await desk.call.reply_task
    assert desk.events[-1]["type"] == "notice" and not desk.call.closed.is_set()


async def test_speech_is_retried_when_the_connection_drops(desk):
    tries = []

    def handler(request):
        tries.append(1)
        if len(tries) == 1:
            raise httpx.RemoteProtocolError("Server disconnected")
        return httpx.Response(200, content=b"\1\0" * 5)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as desk.call.http:
        sound = b"".join([c async for c in TutorCall._speech(desk.call, "Hi.")])
    assert sound == b"\1\0" * 5 and len(tries) == 2


async def test_hangs_up_when_nobody_is_there(desk, monkeypatch):
    monkeypatch.setattr(tutor_call, "GIVE_UP", 0.0)
    await asyncio.wait_for(desk.call._keep_time(), 2)
    assert desk.call.closed.is_set()


def test_keyterms_are_the_unusual_words():
    assert keyterms(["RAG uses embeddings for retrieval", "RAG is a method"]) == ["RAG", "embeddings", "retrieval"]
