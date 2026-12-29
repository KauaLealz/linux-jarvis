"""Policy: the permission engine, questions, action log and undo (K04; P3, P5-P7, I4, I5).

rules.py (the decision table: mode x category x app permission x proactive, plus the
loopholes of plan 1894-1921; pure), engine.py (facts -> table -> ask/countdown/refuse,
record; mode and app changes, loosening needs a click), ask.py (questions with the real
fields, 60 s = no, the 10 s countdown, the notification to loosen, open questions freeze
act), apps.py (apps.toml with tomlkit, only the harness writes it; ``read_only_paths``
for the sandbox), log.py (actions table, ``jarvis log [-f]``, 30-day purge), undo.py
(``jarvis undo`` payload kinds), service.py (the subsystem and the mode/apps/log/undo
commands), text.py (strings). types.py is the shared contract (owner: foundation, K02).
Owner: policy (K04).
"""
