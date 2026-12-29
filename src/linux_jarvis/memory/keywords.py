"""Keywords in Portuguese and English for memory items, and search terms for requests.

Every item carries keywords in both languages (plan 2319-2320) so "meeting" finds
"reunião". Correcting an item recomputes them. The search side turns a request
into an FTS5 query: request words + active app + names (plan 2371-2373).

shortcut: a small built-in glossary translates common words; items saved by the
review session carry Claude's own bilingual keywords. Evolve to a larger word list
when recall misses show up in the 30 proof tasks.
Owner: memory (K07).
"""

from __future__ import annotations

import re
import unicodedata

STOPWORDS = frozenset(
    """
    a o as os um uma uns umas de do da dos das no na nos nas em ao aos à às por pelo pela pelos pelas para pra
    pro com sem sob sobre e ou mas que se seu sua seus suas meu minha meus minhas teu tua nosso nossa ele ela
    eles elas eu tu voce você vocês nós me te lhe isso isto esse essa este esta aquele aquela aqui ali lá la
    é sao são foi era ser estar está esta estão tem têm ter vai vou como quando onde qual quais quem muito
    mais menos já ja também tambem não nao sim lembra lembre lembrar esquece esquecer guarda anota sempre
    the an and or but of to in on at by for with without from is are was were be been being it its this that
    these those he she they them his her their my your our me you we i do does did have has had will would
    can could should about into over under than then so not yes no remember forget always please
    """.split()  # noqa: SIM905 - a word list reads better as text
)

#: Portuguese -> English pairs (both directions are used).
_PAIRS = """
reunião meeting; reuniões meetings; trabalho work; projeto project; projetos projects; casa home;
esposa wife; marido husband; filho son; filha daughter; mãe mother; pai father; irmão brother;
irmã sister; amigo friend; amiga friend; chefe boss; equipe team; time team; empresa company;
cliente client; clientes clients; aniversário birthday; médico doctor; consulta appointment;
email email; e-mail email; correio mail; pasta folder; arquivo file; arquivos files; relatório report;
planilha spreadsheet; documento document; contrato contract; nota note; notas notes;
fatura invoice; conta account; banco bank; pagamento payment; viagem trip; voo flight;
hotel hotel; endereço address; telefone phone; celular phone; mensagem message; ligação call;
chamada call; agenda calendar; calendário calendar; lembrete reminder; tarefa task; tarefas tasks;
prazo deadline; semana week; mês month; dia day; manhã morning; tarde afternoon; noite night;
segunda monday; terça tuesday; quarta wednesday; quinta thursday; sexta friday; sábado saturday;
domingo sunday; café coffee; almoço lunch; jantar dinner; música music; filme movie; jogo game;
navegador browser; aba tab; janela window; atalho shortcut; atalhos shortcuts; tela screen;
terminal terminal; código code; senha password; site site; página page; link link;
prefere prefers; preferência preference; gosta likes; odeia hates; usa uses; mora lives;
trabalha works; estuda studies; escola school; faculdade college; curso course; idioma language;
português portuguese; inglês english; curto short; longo long; resposta answer; respostas answers;
carro car; cachorro dog; gato cat; saúde health; academia gym; dinheiro money; compras shopping;
mercado market; loja store; escritório office; sala room; prédio building;
ambiente workspace; rotina routine; receita recipe; design design;
designer designer; desenvolvedor developer; programador programmer; gerente manager; vendas sales
"""

_PT_EN: dict[str, str] = {}
_EN_PT: dict[str, str] = {}
for _pair in _PAIRS.replace("\n", " ").split(";"):
    _words = _pair.split()
    if len(_words) == 2:
        _PT_EN.setdefault(_words[0], _words[1])
        _EN_PT.setdefault(_words[1], _words[0])

_WORD = re.compile(r"\w+(?:-\w+)*", re.UNICODE)


def fold(word: str) -> str:
    """Lowercase without accents ("Reunião" -> "reuniao")."""
    nfkd = unicodedata.normalize("NFKD", word.lower())
    return "".join(ch for ch in nfkd if not unicodedata.combining(ch))


_FOLDED_PT_EN = {fold(k): v for k, v in _PT_EN.items()}
_FOLDED_EN_PT = {fold(k): v for k, v in _EN_PT.items()}
_FOLDED_STOP = frozenset(fold(w) for w in STOPWORDS)


def words(text: str) -> list[str]:
    """Content words of ``text``, lowercase, in order, without duplicates."""
    out: list[str] = []
    seen: set[str] = set()
    for raw in _WORD.findall(text):
        w = raw.lower().strip("_-")
        f = fold(w)
        if len(f) < 2 or f in _FOLDED_STOP or f.isdigit() or f in seen:
            continue
        seen.add(f)
        out.append(w)
    return out


def translations(word: str) -> list[str]:
    f = fold(word)
    return [t for t in (_FOLDED_PT_EN.get(f), _FOLDED_EN_PT.get(f)) if t and fold(t) != f]


def keywords(body: str, about: str | None = None, extra: list[str] | tuple[str, ...] = ()) -> list[str]:
    """Keywords for an item: its words, ``about``, given extras and their translations."""
    base = words(f"{about or ''} {body}") + [w.lower() for w in extra if w.strip()]
    out: list[str] = []
    seen: set[str] = set()
    for w in base:
        for k in (w, *translations(w)):
            f = fold(k)
            if f not in seen:
                seen.add(f)
                out.append(k)
    return out


def app_terms(app: str | None) -> list[str]:
    """Search words for an app id or site ("org.gnome.Nautilus" -> ["nautilus"])."""
    if not app:
        return []
    parts = [p for p in re.split(r"[.\-_/:]+", app.lower()) if p]
    skip = {"org", "com", "br", "net", "io", "www", "gnome", "desktop", "kde", "mozilla", "google", "app", "https"}
    return [p for p in parts if p not in skip and len(p) > 1] or parts[-1:]


#: At most this many request words (each with its translations) go into a search.
MAX_GROUPS = 12


def fts_groups(text: str, *, app: str | None = None, names: tuple[str, ...] | list[str] = ()) -> list[list[str]]:
    """Search terms grouped by request word: ``[["reuniao", "meeting"], ["ana"]]``.

    A group matches when any of its terms does (the word or its translation)."""
    groups: list[list[str]] = []
    seen: set[str] = set()
    for w in [*words(text), *app_terms(app), *(n.lower() for n in names)]:
        group: list[str] = []
        for k in (w, *translations(w)):
            for part in _WORD.findall(fold(k)):
                for token in part.replace("-", " ").split():
                    if len(token) >= 2 and token not in seen and token not in _FOLDED_STOP:
                        seen.add(token)
                        group.append(token)
        if group:
            groups.append(group)
        if len(groups) >= MAX_GROUPS:
            break
    return groups


def term(token: str) -> str:
    """One quoted FTS5 term; a prefix match only from three letters on (a two-letter
    prefix matches a large part of the index and makes the search slow)."""
    return f'"{token}"*' if len(token) > 2 else f'"{token}"'


def fts_expr(groups: list[list[str]], *, every: bool = False) -> str:
    """FTS5 MATCH expression: any term (OR), or every group (``every``: AND of ORs).

    Quoted, so FTS5 keywords (AND, NEAR...) and punctuation are harmless."""
    parts = [" OR ".join(term(t) for t in g) for g in groups if g]
    if every:
        return " AND ".join(f"({p})" for p in parts)
    return " OR ".join(parts)


def fts_query(text: str, *, app: str | None = None, names: tuple[str, ...] | list[str] = ()) -> str:
    """An FTS5 MATCH expression: every term (and its translation), OR-ed.

    Empty string when there is nothing to search for.
    """
    return fts_expr(fts_groups(text, app=app, names=names))
