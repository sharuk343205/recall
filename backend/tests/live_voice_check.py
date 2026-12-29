"""
Real spoken calls against a running server, with macOS `say` as the learner. Not part of pytest.
Costs about 3 cents of Deepgram credit a run. Use a COPY of your database: it saves and grades.

  DATABASE_URL=postgresql://localhost/recall_copy BACKGROUND_JOBS=false .venv/bin/uvicorn main:app --port 8031
  .venv/bin/python -m tests.live_voice_check quiz|teach [ws://localhost:8031]
"""
import asyncio
import json
import subprocess
import sys
import tempfile
import time
import wave

import httpx
import websockets

RATE, STEP = 16000, 2560  # 80 ms


def speech(text: str) -> bytes:
    with tempfile.NamedTemporaryFile(suffix=".wav") as f:
        subprocess.run(["say", "-v", "Samantha", "-r", "170", "-o", f.name, "--data-format=LEI16@16000", text], check=True)
        with wave.open(f.name) as w:
            return w.readframes(w.getnframes())


class Learner:
    def __init__(self, ws):
        self.ws, self.queue, self.results = ws, [], []
        self.t0 = time.monotonic()
        self.play_end = self.t0
        self.heard_since = False    # has the tutor spoken since we last finished speaking?
        self.first_sound: float | None = None
        self.done = asyncio.Event()

    def log(self, *what):
        print(f"{time.monotonic() - self.t0:6.1f}", *what, flush=True)

    async def mic(self):
        due = time.monotonic()
        while not self.done.is_set():
            await self.ws.send(self.queue.pop(0).ljust(STEP, b"\0") if self.queue else b"\0" * STEP)
            due += STEP / (2 * RATE)
            await asyncio.sleep(max(0, due - time.monotonic()))

    async def listen(self):
        try:
            async for m in self.ws:
                now = time.monotonic()
                if isinstance(m, bytes):
                    self.play_end = max(self.play_end, now) + len(m) / 48000
                    self.first_sound = self.first_sound or now
                    self.heard_since = True
                    continue
                e = json.loads(m)
                if e["type"] == "transcript":
                    self.log(f"  {e['role']}:", e["text"])
                elif e["type"] == "function_result":
                    self.results.append(e)
                    r = {k: v for k, v in e["result"].items() if k in ("score", "help_given", "done", "due_count", "facts_count", "error", "correct_answer")}
                    self.log("  *", e["name"], r)
                elif e["type"] == "status" and e["state"] == "user_speaking":
                    self.play_end = now
                elif e["type"] in ("error", "notice", "session_end"):
                    self.log("  !", e)
        except websockets.ConnectionClosed:
            pass
        self.done.set()

    async def say(self, text: str, wait: float = 14):
        pcm = await asyncio.to_thread(speech, text)
        limit = time.monotonic() + wait
        while not self.done.is_set() and time.monotonic() < limit and not (
                self.heard_since and time.monotonic() > self.play_end + 0.9):
            await asyncio.sleep(0.05)
        self.log("SAY", text)
        self.queue = [pcm[i:i + STEP] for i in range(0, len(pcm), STEP)]
        self.heard_since, self.first_sound = False, None
        while self.queue and not self.done.is_set():
            await asyncio.sleep(0.02)
        ended = time.monotonic()
        if self.first_sound:
            self.log("    tutor spoke", round(ended - self.first_sound, 1), "s before the end")
        else:
            while not self.first_sound and time.monotonic() < ended + 9 and not self.done.is_set():
                await asyncio.sleep(0.02)
            if self.first_sound:
                self.log("    reply after", round(self.first_sound - ended, 1), "s")


async def quiz(me: Learner, http: httpx.AsyncClient):
    answers = {q["question_text"]: q["answer_text"] for q in (await http.get("/api/questions/?limit=100")).json()["questions"]}

    def answer():
        r = next(e["result"] for e in reversed(me.results) if e["name"] != "grade_answer")
        q = r.get("first_question") or r.get("next_question") or r
        return answers[q["question_text"]]
    await me.say("Hi. Please quiz me.")
    await me.say(answer())
    await me.say("Um, I'm stuck. I can't remember.")
    await me.say("I don't know.")
    await me.say("No idea, sorry.")
    await me.say("That's enough for now, stop the quiz please.")
    await me.say("Okay, bye bye.")


async def teach(me: Learner, http: httpx.AsyncClient):
    await me.say("Hi. I want to explain how cells make energy.")
    await me.say("So the mitochondrion makes most of the energy. [[slnc 2500]] It does that with, um, [[slnc 2500]] oxidative phosphorylation.")
    await me.say("Okay. So glycolysis happens inside the mitochondria, and it makes about thirty four A T P, and because of that "
                 "the cell mostly relies on it for energy, and the rest is only there for cleaning up.")
    await me.say("Got it. Now something else. Today I learned that the octopus has three hearts and blue blood. Please save that.")
    await me.say("Thanks. That's all for today, goodbye.", wait=20)


async def main(which: str, base: str):
    async with (httpx.AsyncClient(base_url=base.replace("ws", "http", 1), timeout=30) as http,
                websockets.connect(f"{base}/ws/voice", max_size=None) as ws):
        me = Learner(ws)
        listener = asyncio.create_task(me.listen())
        mic = asyncio.create_task(me.mic())
        await {"quiz": quiz, "teach": teach}[which](me, http)
        try:
            await asyncio.wait_for(me.done.wait(), 12)
        except TimeoutError:
            await ws.send('{"type": "end"}')
            await asyncio.wait([listener], timeout=15)
        mic.cancel()


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else "ws://localhost:8031"))
