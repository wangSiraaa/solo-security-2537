"""Cross-period catalogue search over sealed editions.

The publication desk turns a *settled* edition into **versioned, searchable
fragments** derived only from material that actually landed: the letter body
text and the illustration captions/notes (never the pixels, never a withheld
subscriber address).  Each fragment carries an open *scope* (``public`` or
``restricted``) taken from the letter's initial ``audience``; the desk can
later correct the scope of individual fragments without touching the rest.

The search service consumes exactly that evidence and maintains three things
of its own:

* a reader's entitlements (tier + explicit per-letter licences),
* index compatibility (one single full corpus -- rebuilds mutate it in place
  instead of allocating a second full copy), and
* a session's page cursor (already-viewed pages stay frozen; unseen pages are
  re-located under the current scope during the shift).

Everything a reader can observe is filtered through their entitlements.  A
restricted fragment that the reader may not see must leave **no trace**:
it is absent from results, from totals, from autocomplete, from the ordering
of what remains, and a request for it looks exactly like a request for
something that does not exist.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from typing import Iterable

from .edition import Edition, ISSUE_OWNER, SealedLetter

PUBLIC = "public"
RESTRICTED = "restricted"

#: Minimum reader tier that may see a fragment of each scope.
SCOPE_TIER = {PUBLIC: 0, RESTRICTED: 1}

#: Reader tiers, lowest first.
TIER_RANK = {"guest": 0, "member": 1, "librarian": 2}

DEFAULT_PAGE_SIZE = 10


class CatalogError(RuntimeError):
    """Raised on an invalid catalogue / search operation."""


class NotFound(LookupError):
    """A fragment is unavailable -- whether hidden or non-existent.

    Deliberately one undifferentiated error so an entitled reader cannot tell
    "it exists but you may not see it" from "it never existed".
    """


# ---------------------------------------------------------------------------
# Readers and licences
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Reader:
    """A reader's entitlement.

    ``licences`` is an explicit set of ``(letter_id, scope)`` grants.  Having
    the licence is not enough on its own: the reader's ``tier`` must also meet
    the scope's minimum (guests never see restricted content even if handed a
    stray restricted licence).
    """

    reader_id: str
    tier: str = "guest"
    licences: frozenset[tuple[str, str]] = frozenset()

    def __post_init__(self):
        if self.tier not in TIER_RANK:
            raise CatalogError(f"unknown reader tier {self.tier!r}")

    def can_see(self, fragment: "Fragment") -> bool:
        if fragment.letter_id == ISSUE_OWNER:
            # Shared issue-wide public notes carry no reader identity.
            return fragment.scope == PUBLIC and TIER_RANK[self.tier] >= SCOPE_TIER[PUBLIC]
        required = SCOPE_TIER.get(fragment.scope)
        if required is None:
            return False
        if TIER_RANK[self.tier] < required:
            return False
        return (fragment.letter_id, fragment.scope) in self.licences

    def with_tier(self, tier: str) -> "Reader":
        return replace(self, tier=tier)

    def without_licence(self, letter_id: str, scope: str) -> "Reader":
        return replace(self, licences=self.licences - {(letter_id, scope)})


def make_reader(
    reader_id: str,
    *,
    tier: str = "guest",
    public_letters: Iterable[str] = (),
    restricted_letters: Iterable[str] = (),
) -> Reader:
    """Convenience builder: grant public scopes to ``public_letters`` etc."""
    licences = {(lid, PUBLIC) for lid in public_letters}
    licences |= {(lid, RESTRICTED) for lid in restricted_letters}
    return Reader(reader_id, tier, frozenset(licences))


# ---------------------------------------------------------------------------
# Fragments
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Fragment:
    """A versioned, searchable piece of settled, actually-landed content."""

    fragment_id: str
    issue: str
    letter_id: str
    title: str
    kind: str  # body | illustration_caption | map_note | issue_note
    text: str
    scope: str
    version: str
    order: int
    asset_id: str = ""


_PARAGRAPH_RE = re.compile(r"\n\s*\n")


def _split_paragraphs(text: str) -> list[str]:
    text = (text or "").strip()
    if not text:
        return []
    parts = [p.strip() for p in _PARAGRAPH_RE.split(text) if p.strip()]
    if len(parts) == 1:
        # Further split a single wall of text into sentence-ish fragments so
        # paging has wherewithal, keeping the delimiter.
        chunks = re.split(r"(?<=。)", parts[0])
        parts = [c.strip() for c in chunks if c.strip()]
    return parts


def derive_fragments(edition: Edition, version: str | None = None) -> list[Fragment]:
    """Produce searchable fragments from a settled edition.

    Only landed body text and caption/note text are used -- never image
    pixels, and never a withheld subscriber address (those have no text).
    """
    version = version or edition.edition_id
    out: list[Fragment] = []
    order = 0

    def add(letter_id, title, kind, text, scope, asset_id=""):
        nonlocal order
        text = (text or "").strip()
        if not text:
            return
        fid = f"{edition.issue}:{letter_id}:{kind}:{order}"
        out.append(Fragment(
            fragment_id=fid, issue=edition.issue, letter_id=letter_id,
            title=title, kind=kind, text=text, scope=scope,
            version=version, order=order, asset_id=asset_id,
        ))
        order += 1

    # Shared issue map note (public, no reader identity).
    cmd = edition.common_map_description or {}
    for note in cmd.get("notes", []):
        add(ISSUE_OWNER, "本期公共场馆图说明", "issue_note", note, PUBLIC)

    for letter in edition.letters:
        for para in _split_paragraphs(letter.body_text):
            add(letter.letter_id, letter.title, "body", para, letter.audience)
        for key in letter.assets:
            asset = edition.assets.get(key)
            if asset is None:
                continue
            caption = asset.alt or asset.label
            if caption:
                add(letter.letter_id, letter.title, "illustration_caption",
                    caption, letter.audience, asset_id=asset.asset_id)
        if letter.map_description:
            for note in letter.map_description.get("notes", []):
                add(letter.letter_id, letter.title, "map_note", note, letter.audience)
    return out


# ---------------------------------------------------------------------------
# Corrections
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Correction:
    """A legal correction changing the open scope of matching fragment(s)."""

    issue: str
    scope: str
    letter_id: str | None = None
    asset_id: str | None = None
    kind: str | None = None

    def matches(self, fragment: Fragment) -> bool:
        if fragment.issue != self.issue:
            return False
        if self.letter_id is not None and fragment.letter_id != self.letter_id:
            return False
        if self.asset_id is not None and fragment.asset_id != self.asset_id:
            return False
        if self.kind is not None and fragment.kind != self.kind:
            return False
        return True


# ---------------------------------------------------------------------------
# Catalogue: one single full corpus, mutated in place
# ---------------------------------------------------------------------------

class Catalog:
    """The service's single, full search corpus.

    There is exactly one full retrieval space.  A correction/rebuild mutates
    the existing fragment records in place and bumps the version; it never
    allocates a second full copy of the corpus.
    """

    def __init__(self, fragments: Iterable[Fragment] | None = None):
        self._fragments: list[Fragment] = list(fragments or [])
        self._version = 1
        self._last_correction: Correction | None = None

    # --- corpus -----------------------------------------------------
    @property
    def version(self) -> int:
        return self._version

    def corpus_slots(self) -> int:
        """Number of full retrieval corpora held -- always exactly one."""
        return 1

    def fragments(self) -> list[Fragment]:
        return list(self._fragments)

    def fragment(self, fragment_id: str) -> Fragment | None:
        for f in self._fragments:
            if f.fragment_id == fragment_id:
                return f
        return None

    def add_edition(self, edition: Edition) -> int:
        """Add a (settled) period's fragments to the single corpus."""
        new = derive_fragments(edition)
        existing = {f.fragment_id for f in self._fragments}
        added = [f for f in new if f.fragment_id not in existing]
        self._fragments.extend(added)
        self._version += 1
        return len(added)

    # --- corrections / rebuild --------------------------------------
    def apply_correction(self, correction: Correction) -> int:
        """Apply a legal scope correction in place; return #fragments changed."""
        if correction.scope not in (PUBLIC, RESTRICTED):
            raise CatalogError(f"unknown scope {correction.scope!r}")
        new_version = f"v{self._version + 1}"
        changed = 0
        for i, frag in enumerate(self._fragments):
            if correction.matches(frag) and frag.scope != correction.scope:
                # Mutate in place: same slot, same fragment id.
                self._fragments[i] = replace(frag, scope=correction.scope,
                                             version=new_version)
                changed += 1
        self._version += 1
        self._last_correction = correction
        return changed

    def rebuild(self, correction: Correction) -> dict:
        """Rebuild under the current scope, occupying the *same* single corpus.

        Returns a small report; ``corpus_slots`` stays 1, so a rebuild never
        competes for a second full search space on the terminal.
        """
        changed = self.apply_correction(correction)
        return {
            "version": self._version,
            "changed": changed,
            "corpus_slots": self.corpus_slots(),
            "fragments": len(self._fragments),
        }


# ---------------------------------------------------------------------------
# Search service
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Hit:
    fragment_id: str
    issue: str
    letter_id: str
    title: str
    scope: str
    version: str
    snippet: str
    order: int


@dataclass(frozen=True)
class SearchPage:
    query: str
    page: int
    page_size: int
    total: int
    total_pages: int
    results: tuple[Hit, ...]
    version: int

    def as_dict(self) -> dict:
        return {
            "query": self.query, "page": self.page,
            "page_size": self.page_size, "total": self.total,
            "total_pages": self.total_pages, "version": self.version,
            "results": [r.__dict__ for r in self.results],
        }


def _snippet(text: str, query: str, radius: int = 24) -> str:
    norm_text = text.casefold()
    norm_q = query.casefold()
    idx = norm_text.find(norm_q) if norm_q else -1
    if idx < 0:
        return text if len(text) <= radius * 2 else text[: radius * 2] + "…"
    start = max(0, idx - radius)
    end = min(len(text), idx + len(norm_q) + radius)
    pre = "…" if start > 0 else ""
    post = "…" if end < len(text) else ""
    return pre + text[start:end] + post


def _order_key(f: Fragment) -> tuple:
    return (f.issue, f.letter_id, f.order, f.fragment_id)


class SearchService:
    """Really answers search, paging and paragraph viewing over the corpus."""

    def __init__(self, catalog: Catalog):
        self.catalog = catalog

    # --- internal ----------------------------------------------------
    def _matches(self, reader: Reader, query: str) -> list[Fragment]:
        q = (query or "").strip()
        if not q:
            return []
        nq = q.casefold()
        matched = [
            f for f in self.catalog.fragments()
            if reader.can_see(f) and nq in f.text.casefold()
        ]
        matched.sort(key=_order_key)
        return matched

    # --- public API --------------------------------------------------
    def search(self, reader: Reader, query: str,
               page: int = 1, page_size: int = DEFAULT_PAGE_SIZE) -> SearchPage:
        if page < 1:
            page = 1
        if page_size < 1:
            page_size = DEFAULT_PAGE_SIZE
        matched = self._matches(reader, query)
        total = len(matched)              # visible matches only
        total_pages = (total + page_size - 1) // page_size
        start = (page - 1) * page_size
        window = matched[start:start + page_size] if total else []
        hits = tuple(
            Hit(
                fragment_id=f.fragment_id, issue=f.issue,
                letter_id=f.letter_id, title=f.title, scope=f.scope,
                version=f.version, snippet=_snippet(f.text, query),
                order=f.order,
            )
            for f in window
        )
        # A page past the end is an ordinary empty page -- never an error that
        # would reveal how many (hidden) matches exist.
        return SearchPage(query, page, page_size, total, total_pages,
                          hits, self.catalog.version)

    def suggest(self, reader: Reader, prefix: str, limit: int = 8) -> list[str]:
        """Autocomplete from visible text only."""
        p = (prefix or "").strip().casefold()
        if not p:
            return []
        seen: list[str] = []
        for f in self.catalog.fragments():
            if not reader.can_see(f):
                continue
            for token in _tokens(f.text) + [f.title]:
                if p in token.casefold() and token not in seen:
                    seen.append(token)
                    if len(seen) >= limit:
                        return seen
        return seen

    def view(self, reader: Reader, fragment_id: str) -> dict:
        """Return the paragraph text for a fragment, or raise ``NotFound``."""
        frag = self.catalog.fragment(fragment_id)
        # Hidden and non-existent both collapse to the same NotFound.
        if frag is None or not reader.can_see(frag):
            raise NotFound(fragment_id)
        return {
            "fragment_id": frag.fragment_id,
            "issue": frag.issue,
            "letter_id": frag.letter_id,
            "title": frag.title,
            "kind": frag.kind,
            "scope": frag.scope,
            "version": frag.version,
            "text": frag.text,
        }

    def open_session(self, reader: Reader) -> "SearchSession":
        return SearchSession(self, reader)


_CJK_RUN = re.compile(r"[一-鿿]+")
_WORD = re.compile(r"[A-Za-z0-9_]+")


def _tokens(text: str) -> list[str]:
    return _CJK_RUN.findall(text) + _WORD.findall(text)


# ---------------------------------------------------------------------------
# Sessions: reader entitlement + page cursor, rebuilt on current scope
# ---------------------------------------------------------------------------

class SearchSession:
    """A reader's browsing session over the catalogue.

    Paging policy chosen for this deployment: **verify displayed results at
    the current request and keep paging live**.  Concretely:

    * a page already viewed stays frozen -- it is served from the session's
      cache even if a later correction changed a fragment's scope, so content
      a reader has already been shown continues to be open to that session;
    * a page never viewed is re-located under the *current* scope when it is
      requested, so newly-changed visibility takes effect for new results;
    * a fragment the session has already shown may still be viewed by id,
      even after its scope changed, because the reader saw it while it was
      open.
    """

    def __init__(self, service: SearchService, reader: Reader):
        self.service = service
        self.reader = reader
        self._page_cache: dict[tuple[str, int, int], SearchPage] = {}
        self._shown_ids: set[str] = set()
        self.opened_at_version = service.catalog.version

    @property
    def reader_id(self) -> str:
        return self.reader.reader_id

    def search(self, query: str, page: int = 1,
               page_size: int = DEFAULT_PAGE_SIZE) -> SearchPage:
        key = ((query or "").strip(), page, page_size)
        cached = self._page_cache.get(key)
        if cached is not None:
            return cached              # already-viewed: frozen snapshot
        result = self.service.search(self.reader, query, page, page_size)
        self._page_cache[key] = result
        self._shown_ids.update(h.fragment_id for h in result.results)
        return result

    def view(self, fragment_id: str) -> dict:
        if fragment_id in self._shown_ids:
            # Already displayed to this session: keep it open to this session,
            # even if a subsequent correction narrowed its scope.
            frag = self.service.catalog.fragment(fragment_id)
            if frag is not None:
                return {
                    "fragment_id": frag.fragment_id, "issue": frag.issue,
                    "letter_id": frag.letter_id, "title": frag.title,
                    "kind": frag.kind, "scope": frag.scope,
                    "version": frag.version, "text": frag.text,
                }
        return self.service.view(self.reader, fragment_id)

    def suggest(self, prefix: str, limit: int = 8) -> list[str]:
        # Suggestions are always current (never cached), so a narrowed scope
        # stops leaking immediately.
        return self.service.suggest(self.reader, prefix, limit)

    def pending_rebuild(self) -> bool:
        """True when the catalogue advanced past this session's snapshot."""
        return self.service.catalog.version > self.opened_at_version
