"""A made-up owner, so someone trying the phone line can hear what the real
owner hears without hearing anything about them.

Everything here is invented. It lives in memory, one copy for each call, and is
gone when the caller hangs up. It goes through the same code as the owner's own
call (`phone_talk.reply`): only the memory he answers from is different.
"""

from __future__ import annotations

from flint.core.flint import Flint
from flint.core.memory import Memory
from flint.core.state import State

FACTS = {
    "name": "Sam",
    "job": "teaches science at a secondary school",
    "workshop": "a shed at the bottom of the garden, with no heating",
}

# The last one is the one he was on most recently.
PROJECTS = (
    {
        "name": "Grandad's radio",
        "goal": "Get a 1962 valve radio playing again without changing how it looks",
        "decisions": (("Keep the original cloth on the speaker", "it is faded but not torn"),),
        "problem": ("It hums loudly once it has warmed up",),
        "next": ("Replace the two leaking capacitors", "Clean the tuning dial"),
    },
    {
        "name": "Walnut desk lamp",
        "goal": "A bedside lamp with a walnut base, for his sister's birthday in March",
        "decisions": (("A linen shade instead of a glass one", "the glass made it top heavy"),),
        "problem": (),
        "next": ("Cut the slot for the cord", "Oil the base"),
    },
    {
        "name": "Greenhouse monitor",
        "goal": "A solar box that texts him when the greenhouse gets too hot or too dry",
        "decisions": (
            ("A small ESP32 board instead of a Raspberry Pi",
             "it runs for a week on the battery, and the Pi lasted a day"),
            ("Check the soil every ten minutes", "checking all the time drained the battery"),
        ),
        "problem": ("The thermometer reads three degrees too high in direct sun",),
        "next": ("Solder on the second soil sensor", "Print a lid with a deeper rain lip"),
        "question": "Should it ring him instead of texting when it passes 35 degrees?",
        "said": (
            ("User", "I moved the thermometer to the north side, but I haven't checked it yet."),
            ("Flint", "Good. If it still reads high tomorrow, the box itself is warming up."),
        ),
    },
)


class MadeUpOwner:
    """What `phone_talk.reply` needs to know of someone: their state and memory."""

    _owner_briefing = Flint._owner_briefing

    def __init__(self) -> None:
        self.state = State(":memory:")
        self.memory = Memory(self.state)
        for key, value in FACTS.items():
            self.state.learn(key, value)
        for project in PROJECTS:
            pid = self.project_id = self.state.create_project(project["name"], project["goal"])
            for decision, why in project["decisions"]:
                self.state.record_decision(pid, decision, why)
            for kind in ("problem", "next"):
                for body in project[kind]:
                    self.state.log_step(pid, kind, body)
            if "question" in project:
                self.state.ask(pid, project["question"])
            for role, body in project.get("said", ()):
                self.state.log_turn(role, body, pid)
