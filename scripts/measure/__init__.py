"""K01 measurement kit (version 0.0): what only the user's PC can tell (plan 2827-2868, 1374-1395).

Run once by the user:  ``uv run python -m scripts.measure``  (docs/measure.md).

* budget.py   targets, the plan's fallbacks, the time-budget lines (plan 1597-1621), word
              error, the markdown report. Pure.
* prompt.py   every step explains itself and waits: Enter runs it, Esc skips it, q quits.
* sources.py  the real hardware and services behind the steps (mic + speaker, Claude over
              ACP, the desktop through the ``look`` tool) and their stand-ins for
              ``--simulate`` (fixture audio, the fake ACP adapter, a fake desktop).
* steps.py    one function per row of the K01 table.
* kit.py      command line, the order of the steps, results to
              ``~/.local/state/jarvis/measure-<date>.json`` and ``.md``.

It reuses the modules' code (audio.wake/vad/stt/tts/bargein, core.brain/stream/context,
memory, the ``look`` tool and the desktop backend) and reimplements none of it. Reading
windows goes through ``tools.call("look")`` under a read-only policy, and only numbers are
kept: never window text, never what was said in the free-talk part.
"""
