"""The 30 proof tasks (plan 1222-1275), run on the real PC with the real Claude (K32).

``uv run python -m tests.tasks run [ids] [--real|--fake]``; how to use it: docs/tasks.md.

Files: ``catalog.py`` the 30 tasks and their checks; ``model.py`` what a task and a run are;
``pre.py`` preconditions; ``fixtures.py`` files, the local web site and test windows;
``runner.py`` drives a daemon through its socket and writes the results; ``fake_agent.py``
the scripted Claude of ``--fake``; ``fake_claude_code.py`` task 3's Claude Code in ``--fake``;
``notify.py`` the lab's notification clicker; ``lab/`` the isolated lab's setup (``env.sh``,
the ``systemd-run`` stand-in); ``test_harness.py`` the harness's own tests.
"""
