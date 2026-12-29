"""App-audio capture for ``listen``: call detection, parec per stream, transcript,
Meet caption names, summary (K20, K21; O1-O7). Plan 726-805 and 2220-2249.
Acting module: only linux_jarvis.tools may import it. Owner: capture.

Files: pulse.py (streams, app ids), detect.py (call = mic + sound > 1.2 s),
track.py (parec, cut at pauses into <= 20 s chunks), meet.py (captions, mute button),
store.py (captures, capture_lines, 30-day retention), engine.py (sessions, stop rules,
transcription; audio thread), summary.py (minutes, decisions, tasks), notify.py
(questions as notifications), texts.py (strings), service.py (subsystem, backend,
``listen`` command, offers, end of meeting).
"""
