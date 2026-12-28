"""Call Flint: a phone line to him over Twilio Conversation Relay.

Twilio turns the caller's voice into text and his text into a voice. In
between is one WebSocket, and this module is all that answers it:

    phone -> Twilio -> wss:// tunnel -> 127.0.0.1:8750 (here) -> his brain

The rules, in the order they are enforced:

1. Only Twilio gets in. Every connection must carry a valid
   X-Twilio-Signature; anything else is refused before it can say a word.
   This port serves the phone and nothing else, so his page stays private.
2. A caller can talk, never act. Calls go to flint.core.phone_talk, which has
   no path to his planner, hands, files, machines or settings.
3. Every caller is a guest until the owner's own number *and* the code on the
   keypad have both been given. Caller ID alone can be faked. The code is
   never spoken, logged or shown to the model.
4. A demo code, if there is one, lets anyone play a made-up owner. It opens
   nothing real, and to every rule here that caller is still a guest.
5. Guest calls are limited in length and number: they cost the owner money.

Set up with `python -m flint.phone --setup`; start with `run_server.py --phone`.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import getpass
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import threading
import time
from http import HTTPStatus
from pathlib import Path
from urllib.parse import urlsplit
from xml.sax.saxutils import quoteattr

log = logging.getLogger("flint.phone")

PORT = 8750
SETTINGS_FILE = Path("~/.flint/phone.json")
GREETING = "Hello, this is Flint, an A I assistant. Go ahead."
DEMO_GREETING = ("Hello, this is Flint, an A I assistant. If you have a demo code, key it in, "
                 "then press pound. Or just talk to me.")

# ElevenLabs voices, spoken by Twilio. James, an English butler, is his voice;
# George is one of ElevenLabs' own, for when Twilio won't take James.
VOICES = {"james": "xru6qZB94sJdkyqP12qN-v4", "george": "JBFqnCBsd6RMkjVDRZzb-v4"}
VOICE = "james"

MAX_CALLS = 3               # at once
GUEST_CALL_S = 8 * 60       # Twilio's trial cuts calls at ten minutes anyway
OWNER_CALL_S = 30 * 60
SILENCE_S = 90              # nobody has said anything: hang up
GUEST_CALLS_A_DAY = 40
CODE_TRIES = 3              # per call
CODE_TRIES_AN_HOUR = 6      # from his number, across calls; then no code works for an hour
THINKING_S = 2.5            # silence on a phone sounds like a dropped call
GOODBYE_S = 7               # time to hear the last words before hanging up
HISTORY_TURNS = 8
MAX_SAID = 1000

THINKING = "One moment."
WRONG_CODE = "That isn't right."
RIGHT_CODE = "Good to hear from you. What do you need?"
DEMO_OPEN = ("That's the demo. For this call you're Sam, a made-up maker with three projects. "
             "Ask me what's next on the greenhouse monitor, or tell me to remind you of something.")
BUSY = "I'm sorry, the line is busy. Please try again later."
TIME_UP = "I'm afraid that's all the time I have on the phone. Goodbye."
QUIET = "I can't hear anyone, so I'll hang up. Goodbye."
CANT_THINK = "I'm sorry, I can't get my thoughts together just now. Please try again in a few minutes."


# ---- settings: one private file, never in the repository ------------------

def _saved(path: Path | None = None) -> dict:
    try:
        data = json.loads((path or SETTINGS_FILE).expanduser().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    return data if isinstance(data, dict) else {}


def load_settings(path: Path | None = None) -> dict:
    data = _saved(path)
    token = os.environ.get("TWILIO_AUTH_TOKEN")
    return {**data, "auth_token": token} if token else data


def save_settings(settings: dict, path: Path | None = None) -> None:
    path = (path or SETTINGS_FILE).expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as out:
        json.dump(settings, out, indent=1)


def set_voice(name: str) -> None:
    save_settings({**_saved(), "voice": name})   # not a token that came from outside the file


def set_demo(on: bool) -> None:
    """The demo code is meant to be given out, so it is kept as it is, not as a hash."""
    settings = _saved()
    code = settings.pop("demo_code", None)
    if on:
        while not code or right_code(code, settings.get("code")):    # never his own
            code = f"{secrets.randbelow(10**6):06d}"
        settings["demo_code"] = code
    save_settings(settings)


def missing(settings: dict) -> str | None:
    """What still has to be set before the line can open, in plain words."""
    if not settings.get("auth_token"):
        return "the Twilio Auth Token isn't set"
    url = urlsplit(str(settings.get("public_url") or ""))
    if url.scheme != "wss" or not url.hostname or url.query or url.fragment:
        return "the public address isn't set, or isn't a wss:// address"
    return None


def hash_code(code: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    made = hashlib.scrypt(code.encode(), salt=salt, n=2**14, r=8, p=1)
    return f"{salt.hex()}${made.hex()}"


def right_code(code: str, stored: str | None) -> bool:
    try:
        salt, _made = str(stored).split("$")
        return hmac.compare_digest(hash_code(code, bytes.fromhex(salt)), str(stored))
    except ValueError:
        return False


def same_number(a: str | None, b: str | None) -> bool:
    a, b = (re.sub(r"\D", "", str(n or "")) for n in (a, b))
    return len(a) >= 7 and a == b


# ---- is this really Twilio? ------------------------------------------------

def signature(token: str, url: str, params: dict | None = None) -> str:
    """Twilio's signature: HMAC-SHA1 over the address and any form fields."""
    signed = url + "".join(k + v for k, v in sorted((params or {}).items()))
    return base64.b64encode(
        hmac.new(token.encode(), signed.encode(), hashlib.sha1).digest()).decode()


def genuine(token: str | None, public_url: str, given: str | None) -> bool:
    """Checked against the address *we* are set up with, never the one the
    request claims. The same address may be signed as wss:// or https://."""
    if not token or not given:
        return False
    rest = public_url.split("://", 1)[-1]
    return any([hmac.compare_digest(signature(token, f"{scheme}://{rest}").encode(),
                                    given.encode())
                for scheme in ("wss", "https")])


def twiml(public_url: str, greeting: str = GREETING, voice: str | None = None) -> str:
    """What to paste into a TwiML Bin. Anything the caller says stops him."""
    settings = {
        "url": public_url, "welcomeGreeting": greeting, "interruptible": "any",
        "welcomeGreetingInterruptible": "any", "dtmfDetection": "true",
        "reportInputDuringAgentSpeech": "any",
        "ttsProvider": "ElevenLabs", "voice": VOICES.get(voice or VOICE, VOICES[VOICE]),
    }
    inside = " ".join(f"{k}={quoteattr(v)}" for k, v in settings.items())
    return ('<?xml version="1.0" encoding="UTF-8"?>\n<Response>\n  <Connect>\n'
            f"    <ConversationRelay {inside} />\n  </Connect>\n</Response>")


def to_paste(settings: dict) -> str:
    return twiml(settings["public_url"], DEMO_GREETING if settings.get("demo_code") else GREETING,
                 settings.get("voice"))


# ---- one call ----------------------------------------------------------------

class Call:
    def __init__(self, line: "PhoneLine", ws) -> None:
        self.line, self.ws = line, ws
        self.number = ""
        self.owner = False
        self.talk = line.talk                # a demo has its own
        self.digits, self.tries = "", 0
        self.history: list[tuple[str, str]] = []
        self.turn: dict | None = None        # the exchange still in the air
        self.answering: asyncio.Task | None = None
        self.stop = threading.Event()
        self.began = self.heard_at = time.monotonic()
        self.over = False

    async def say(self, text: str, last: bool = True) -> None:
        # The space matters: Twilio joins pieces exactly as they are sent.
        await self.ws.send(json.dumps(
            {"type": "text", "token": text + (" " if text and not last else ""), "last": last}))

    def hush(self) -> None:
        """Stop him: nothing more is said, and his place in the queue is given
        up so the next answer doesn't wait behind this one."""
        self.stop.set()
        if self.answering:
            self.answering.cancel()

    async def hang_up(self, words: str) -> None:
        self.over = True
        self.hush()
        await self.say(words)
        await asyncio.sleep(self.line.goodbye_s)
        await self.ws.send(json.dumps({"type": "end"}))
        await self.ws.close()

    async def run(self) -> None:
        watch = asyncio.create_task(self._watch_the_clock())
        try:
            async for raw in self.ws:
                try:
                    event = json.loads(raw)
                except ValueError:
                    continue
                if isinstance(event, dict) and not self.over:
                    await self._on(event)
        finally:
            watch.cancel()
            self.hush()
            await asyncio.gather(watch, *filter(None, [self.answering]), return_exceptions=True)
            self._settle()

    async def _on(self, event: dict) -> None:
        kind = event.get("type")
        if kind == "setup":
            self.number = str(event.get("from") or "")
            refusal = self.line.admit(self)
            log.info("call %s", "refused: busy or over the day's limit" if refusal else "started")
            if refusal:
                await self.hang_up(refusal)
        elif kind == "prompt":
            said = str(event.get("voicePrompt") or "").strip()[:MAX_SAID]
            if said and event.get("last", True):
                self.heard_at = time.monotonic()
                await self._asked(said)
        elif kind == "interrupt":
            self.heard_at = time.monotonic()
            self._talked_over(str(event.get("utteranceUntilInterrupt") or ""))
        elif kind == "dtmf":
            self.heard_at = time.monotonic()
            await self._key(str(event.get("digit") or ""))
        elif kind == "error":
            log.warning("Twilio: %s", str(event.get("description"))[:300])

    # -- the keypad code

    async def _key(self, digit: str) -> None:
        if self.owner:
            return
        if digit == "*":
            self.digits = ""
        elif digit in set("0123456789"):
            self.digits = (self.digits + digit)[-16:]
        elif digit == "#" and self.digits:
            code, self.digits = self.digits, ""
            self.hush()
            self.tries += 1
            who = await self.line.check_code(self.number, code) if self.tries <= CODE_TRIES else None
            if who:
                self._settle()
                # What was said before the code was said by a stranger.
                self.owner, self.history = who == "owner", []
                self.talk = self.line.talk if self.owner else self.line.demo()
                log.info("the owner is on the line" if self.owner else "a demo has started")
                await self.say(RIGHT_CODE if self.owner else DEMO_OPEN)
            else:
                # The same words whatever was wrong, so a stranger learns nothing.
                await self.say(WRONG_CODE)

    # -- talking

    async def _asked(self, said: str) -> None:
        if self.answering and not self.answering.done():
            self.hush()                        # talking over him always stops him
            if self.turn and not self.turn["sent"]:
                # He hadn't begun: the caller only paused mid-sentence.
                said, self.turn = f"{self.turn['said']} {said}"[-MAX_SAID:], None
        self._settle()
        self.stop = threading.Event()
        self.turn = {"said": said, "sent": [], "heard": None, "at": time.time(),
                     "owner": self.owner}
        self.answering = asyncio.create_task(self._answer(self.turn, self.stop))

    def _talked_over(self, heard: str) -> None:
        self.hush()
        if self.turn and self.turn["heard"] is None:
            full = " ".join(self.turn["sent"])
            at = full.find(heard) if heard else -1
            self.turn["heard"] = full[:at + len(heard)] if at >= 0 else heard

    def _settle(self) -> None:
        """Put the last exchange in the call's history as the caller heard it:
        a reply he was talked over in ends where he was stopped."""
        turn, self.turn = self.turn, None
        if not turn:
            return
        reply = turn["heard"] if turn["heard"] is not None else " ".join(turn["sent"])
        self.history += [("Caller", turn["said"]), ("Flint", reply or "(said nothing)")]
        self.history = self.history[-2 * HISTORY_TURNS:]
        if turn["owner"]:
            self.line.remember(turn["said"], reply, turn["at"])

    async def _answer(self, turn: dict, stop: threading.Event) -> None:
        loop = asyncio.get_running_loop()
        pieces: asyncio.Queue = asyncio.Queue()

        def on_sentence(text: str) -> bool:    # called from the model's thread
            if stop.is_set():
                return False
            loop.call_soon_threadsafe(pieces.put_nowait, text)
            return True

        async def think() -> None:
            try:
                await self.talk(turn["said"], list(self.history), turn["owner"], on_sentence)
            finally:
                loop.call_soon(pieces.put_nowait, None)

        thinking = asyncio.create_task(think())
        try:
            waited = False
            while True:
                try:
                    limit = None if waited or turn["sent"] else self.line.thinking_s
                    piece = await asyncio.wait_for(pieces.get(), limit)
                except TimeoutError:
                    waited = True
                    if not stop.is_set():
                        await self.say(THINKING)
                    continue
                if piece is None or stop.is_set():
                    break
                turn["sent"].append(piece)
                await self.say(piece, last=False)
            if stop.is_set():
                return
            await thinking                     # raises whatever went wrong
            if turn["sent"]:
                await self.say("")
            else:
                raise RuntimeError("no reply")
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            if self.over or getattr(self.ws, "close_code", None) is not None:
                return
            log.warning("couldn't answer a caller: %s", exc)
            await self.say(CANT_THINK)
        finally:
            thinking.cancel()

    async def _watch_the_clock(self) -> None:
        while not self.over:
            await asyncio.sleep(0.5 if self.line.silence_s > 5 else 0.02)
            now = time.monotonic()
            busy = self.answering and not self.answering.done()
            if now - self.began > (OWNER_CALL_S if self.owner else self.line.guest_call_s):
                await self.hang_up(TIME_UP)
            elif not busy and now - self.heard_at > self.line.silence_s:
                await self.hang_up(QUIET)


# ---- the line ------------------------------------------------------------------

class PhoneLine:
    """`talk(said, history, owner, on_sentence)` is his brain,
    `remember(said, reply, at)` keeps the owner's side of a call, and `demo()`
    gives a `talk` that knows only a made-up owner."""

    def __init__(self, settings: dict, talk, remember, demo=None) -> None:
        self.settings, self.talk, self.remember, self.demo = settings, talk, remember, demo
        self.calls: set[Call] = set()
        self.guest_calls: list[float] = []
        self.failed: list[float] = []
        self.guest_call_s, self.silence_s = GUEST_CALL_S, SILENCE_S
        self.goodbye_s, self.thinking_s = GOODBYE_S, THINKING_S
        self.server = None

    def admit(self, call: Call) -> str | None:
        """None to let the call go on, or the words to turn it away with."""
        now = time.time()
        self.guest_calls = [t for t in self.guest_calls if now - t < 86400]
        if len(self.calls) > MAX_CALLS:
            return BUSY
        # His own number isn't counted, so strangers can't use up his calls.
        if not same_number(call.number, self.settings.get("owner_number")):
            if len(self.guest_calls) >= GUEST_CALLS_A_DAY:
                return BUSY
            self.guest_calls.append(now)
        return None

    async def check_code(self, number: str, code: str) -> str | None:
        """Whose code it is: "owner", "demo" or None."""
        if self.demo and hmac.compare_digest(code, str(self.settings.get("demo_code") or "")):
            return "demo"
        now = time.time()
        self.failed = [t for t in self.failed if now - t < 3600]
        if len(self.failed) >= CODE_TRIES_AN_HOUR:
            return None
        # Both are always checked, so the time taken gives nothing away.
        right = await asyncio.to_thread(right_code, code, self.settings.get("code"))
        his_number = same_number(number, self.settings.get("owner_number"))
        if right and his_number:
            self.failed = []
            return "owner"
        if his_number:       # no other number can get in, so it can't lock him out either
            self.failed.append(now)
        return None

    def _only_twilio(self, connection, request):
        url = self.settings["public_url"]
        if (request.path == (urlsplit(url).path or "/")
                and genuine(self.settings["auth_token"], url,
                            request.headers.get("X-Twilio-Signature"))):
            return None
        log.warning("refused a connection that wasn't from Twilio")
        return connection.respond(HTTPStatus.FORBIDDEN, "")

    async def _handle(self, ws) -> None:
        from websockets.exceptions import ConnectionClosed
        call = Call(self, ws)
        self.calls.add(call)
        try:
            await call.run()
        except ConnectionClosed:
            pass                               # they hung up
        finally:
            self.calls.discard(call)
            log.info("call ended")

    async def open(self, port: int = PORT) -> int:
        problem = missing(self.settings)
        if problem:
            raise RuntimeError(f"{problem}; run `python -m flint.phone --setup`")
        try:
            from websockets.asyncio.server import serve
        except ImportError as exc:
            raise RuntimeError("the phone line needs `pip install websockets`") from exc
        self.server = await serve(
            self._handle, "127.0.0.1", port, process_request=self._only_twilio,
            max_size=64 * 1024, open_timeout=10)
        return self.server.sockets[0].getsockname()[1]

    async def close(self) -> None:
        if self.server:
            self.server.close()
            await self.server.wait_closed()


# ---- setting it up ---------------------------------------------------------------

def setup(ask=input, ask_secret=getpass.getpass) -> str:
    settings = load_settings()
    url = ask("Public address from your tunnel (wss://...): ").strip() or settings.get("public_url", "")
    settings["public_url"] = re.sub(r"^https://", "wss://", url)
    token = ask_secret("Twilio Auth Token (hidden; Enter keeps the saved one): ").strip()
    settings["auth_token"] = token or settings.get("auth_token", "")
    problem = missing(settings)
    if problem:
        return f"Nothing saved: {problem}."
    number = ask("Your own phone number, with country code (Enter for guests only): ").strip()
    if number:
        code = ask_secret("Choose a keypad code, 6 to 12 digits (hidden): ").strip()
        if not re.fullmatch(r"[0-9]{6,12}", code) or code != ask_secret("Same code again: ").strip():
            return "Nothing saved: the code must be 6 to 12 digits, typed the same twice."
        if code == settings.get("demo_code"):
            return "Nothing saved: that's the demo code, which other people have. Choose another."
        settings.update(owner_number=number, code=hash_code(code))
    save_settings(settings)
    return ("Saved. Paste this into a TwiML Bin in the Twilio Console and point your "
            f"number at it:\n\n{to_paste(settings)}")


if __name__ == "__main__":
    import flint
    flint.carry_over()
    parser = argparse.ArgumentParser(description="Set up the phone line to Flint.")
    parser.add_argument("--setup", action="store_true", help="save the address, token, number and code")
    parser.add_argument("--twiml", action="store_true", help="show what to paste into Twilio")
    parser.add_argument("--voice", choices=sorted(VOICES),
                        help="change his phone voice, and show what to paste into Twilio")
    parser.add_argument("--demo", choices=("on", "off"),
                        help="a code anyone can use to try him with a made-up owner's projects")
    args = parser.parse_args()
    if args.setup:
        print(setup())
    elif args.twiml or args.voice or args.demo:
        if args.voice:
            set_voice(args.voice)
        if args.demo:
            set_demo(args.demo == "on")
        settings = load_settings()
        if args.demo == "on":
            print(f"Demo code: {settings['demo_code']}\nRestart Flint, and paste this into Twilio again:\n")
        problem = missing(settings)
        print(f"Not yet: {problem}." if problem
              else to_paste(settings))
    else:
        parser.print_help()
