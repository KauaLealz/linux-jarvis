"""Memory: text files as the source of truth, SQLite as the index (K07, K24, K25, K26; M1-M6).

files.py (profile.md, facts.md, corrections.md, apps/*.md, journal/*.md; one item per
line with date, origin and keywords), keywords.py (PT+EN keywords, FTS query),
filter.py (passwords, codes, cards, CPF/CNPJ/RG refused before any write), index.py
(FTS5 search mixing rank, recency and usefulness; rebuild from files), changes.py
(change log for undo and the weekly summary), store.py (MemoryCore + MemoryService,
the "memory" backend; context lines), recipes.py (TOML recipes, the "recipes"
backend, the recipe a turn that worked teaches by itself), learn.py ("aprende
isso"), review.py (post-conversation review, weekly summary), retention.py (30
days for requests, actions, offers, tool outputs), asking.py (records whether the
user said yes), seed.py (app notes shipped by the browser module),
events.py, text.py (strings), service.py (the subsystem).
Plan 856-953 and 2301-2423. schema.sql and db.py are shared contracts (owner:
foundation, K02); api.py too.
Owner: memory.
"""
