"""Terminal screens (textual/rich).

* status.py  - ``jarvis status`` rendering (plan 494-512). Owner: foundation (K02).
* setup.py   - first analysis screen (plan 287-307). Owner: setup (K05).
* apps.py    - ``jarvis apps`` permission list (plan 526-538). Owner: setup (K05).
* memory.py  - ``jarvis memory`` browse/search/fix, recipes included. Owner: memory (K07, K26).

Screens talk to the daemon only through protocol.py; they never import acting modules.
"""
