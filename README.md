# F.L.I.N.T.

**Fast Local Intelligence, No Tethers.** A local-first AI assistant that runs on your own hardware, spreads work across several machines, and asks before it changes anything.

![Flint's control panel](docs/images/panel.jpg)

Flint plans with a language model running on an 8 GB consumer GPU, then hands tasks to whichever machine is best placed to do them: a desktop, a laptop or a Raspberry Pi. By default, no cloud model is involved.

## What's interesting here

- **Distributed task scheduling.** A request becomes a dependency graph of tasks. Workers advertise what they can do over a NATS message bus, and the scheduler scores them on queue depth, CPU load, battery and free VRAM. No machine is hard-coded by name. ([`scheduler.py`](flint/core/scheduler.py), [`planner.py`](flint/core/planner.py))
- **Safe hardware control.** An MQTT bridge passes commands to microcontrollers such as ESP32s. It rejects any actuation without an idempotency key, because a retried "rotate joint 3" moves the arm twice. When given an acknowledgement topic, it reports success only once the device confirms. ([`hardware.py`](flint/worker/handlers/hardware.py))
- **A phone line that can talk but never act.** Ring Flint through Twilio Conversation Relay and the model on the PC answers. No call, not even the owner's, can reach files, controls or approvals. ([`phone.py`](flint/phone.py), [more below](#call-flint))
- **A practice lab where models learn from failure.** Writer, tester, reviewer and fixer agents attempt problems that are graded by tests they never see. Lessons carry over, and passing runs export as training data. ([`cadlab/`](flint/cadlab))
- **CAD with real measurements.** Flint sets driving dimensions in Onshape, then reads mass, volume and inertia back from the model instead of letting the language model guess. ([`cad_onshape.py`](flint/worker/handlers/cad_onshape.py))
- **Permission as architecture.** OS changes and mouse or keyboard control wait for approval. Text Flint reads in files, web pages or messages can never grant permission.
- **Local voice and vision.** Speech recognition, speech synthesis, speaker recognition and screen understanding run on the machine.
- **A quantum experiment.** An optional mode sends small optimization problems to an IBM quantum computer and checks each answer classically. [HYBRID.md](HYBRID.md) covers the results and what quantum does *not* help with.

## How it fits together

```mermaid
flowchart LR
    You([You: text or voice]) --> Core
    subgraph Brain[Main machine]
        Core[Core: planner, memory, approvals] <--> LLM[Local LLM via Ollama]
        Core --> Sched[Scheduler]
    end
    Sched <--> Bus{{NATS bus}}
    Bus <--> Desk[Desktop worker]
    Bus <--> Lap[Laptop worker]
    Bus <--> Pi[Raspberry Pi worker]
    Pi <-->|MQTT| HW[Microcontrollers]
```

## Call Flint

![A caller reaches Twilio, which sends text through a signed connection to the owner's PC, where a talk-only module asks a local model](docs/images/phone-line.svg)

Twilio Conversation Relay turns the caller's speech into text and Flint's text into speech. The thinking happens on the owner's PC, with no cloud language model. Twilio and its speech providers do handle the words of the call.

- **Everyone starts as a guest.** A guest gets good company and nothing about the owner. Guest calls aren't saved to Flint's memory.
- **Two proofs for the owner.** Caller ID can be faked, so the owner's number isn't enough: they also type a code on the keypad. Then Flint knows their projects and can take a note for later and read it back.
- **A demo anyone can try.** A separate demo code opens a made-up owner with made-up projects. It runs the same code as the owner's call, on invented memory. ([`phone_demo.py`](flint/core/phone_demo.py))
- **Talking over him stops him.** Flint remembers only the part of the reply the caller heard, so the conversation carries on from the right place.
- **Only Twilio gets in.** Every connection must carry a valid Twilio signature, and the phone has its own port, separate from the control panel.
- **Calls have limits.** Guests get up to 8 minutes a call and 40 calls a day between them, and a silent line is hung up.

To set it up, follow [Call Flint in the manual](docs/MANUAL.md#call-flint-his-phone-line), then start him with:

```bash
python run_server.py --phone
```

## Tech

Python · asyncio · NATS · MQTT · Ollama · SQLite · faster-whisper · Piper · OpenCV · Onshape REST API · Twilio Conversation Relay · Qiskit

The core uses only the standard library. Each worker installs just what its own jobs need.

## Run it

You need Python 3.11+ and [Ollama](https://ollama.com).

```bash
git clone https://github.com/Micron2005/F.L.I.N.T.git flint && cd flint
pip install -r requirements.txt
ollama pull llama3.1:8b-instruct-q4_K_M

./start.sh        # Linux
start.bat         # Windows
```

Then open http://127.0.0.1:8720. If something isn't working, the built-in check says what is missing:

```bash
python run_server.py --config configs/desktop.toml --doctor
```

## Tests

```bash
python -m unittest discover -s tests
```

The suite has about 700 tests and needs no GPU or model.

## Status

In active development. Startup, typed chat and speech recognition are verified on my own Windows PC. Some parts, including the multi-machine and hardware paths, are built but not yet proven on real devices. The phone line passes its tests and a simulated call with the real model, but hasn't taken a real phone call yet. [DIRECTION.md](DIRECTION.md) tracks which is which.

## More

- [Owner's manual](docs/MANUAL.md): every feature and setup option
- [Direction](DIRECTION.md): architecture rules and build order
- [Speed](SPEED.md): making a local model respond quickly on 8 GB of VRAM
