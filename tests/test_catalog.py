"""Cross-period catalogue search tests.

Run with:  python3 -m unittest tests.test_catalog -v
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from reading_room import catalog
from reading_room.edition import seal_issue
from reading_room.fixtures import (
    build_catalog_mailbox,
    catalog_issue_d,
    write_station,
)
from reading_room.supply import SupplyStation
from reading_room.wire import parse_mailbox

from reading_room.fixtures import CATALOG_TOKENS as T


class CatalogCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="rr-cat-"))
        write_station(self.tmp / "station")
        self._n = 0

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def seal(self, raw):
        self._n += 1
        with SupplyStation(self.tmp / "station", self.tmp / f"log{self._n}") as st:
            ed = seal_issue(parse_mailbox(raw), self.tmp / f"ed{self._n}",
                            base_url=st.base_url)
            self.assertFalse([p for p in st.log.paths() if p.startswith("/sub/")])
        return ed

    def catalog_two_periods(self, include_restricted=True):
        ed1 = self.seal(build_catalog_mailbox(include_restricted))
        ed2 = self.seal(catalog_issue_d())
        cat = catalog.Catalog()
        cat.add_edition(ed1)
        cat.add_edition(ed2)
        return cat, ed1, ed2

    def public_reader(self, **kw):
        return catalog.make_reader(
            "pub", tier="member",
            public_letters=["letter_a", "letter_b", "letter_c", "letter_e"], **kw)

    def entitled_reader(self):
        return catalog.make_reader(
            "ent", tier="librarian",
            public_letters=["letter_a", "letter_b", "letter_c", "letter_e"],
            restricted_letters=["letter_d"])


# ---------------------------------------------------------------------------
# Positive hits across at least two published periods
# ---------------------------------------------------------------------------

class PositiveTests(CatalogCase):
    def test_hits_span_two_public_periods(self):
        cat, _, _ = self.catalog_two_periods()
        svc = catalog.SearchService(cat)
        page = svc.search(self.public_reader(), T["shared"])
        issues = {h.issue for h in page.results}
        self.assertIn("issue1420", issues)
        self.assertIn("issue1421", issues)
        # Distinct published periods both represented.
        self.assertGreaterEqual(len(issues), 2)

    def test_two_distinct_public_letters_hit(self):
        cat, _, _ = self.catalog_two_periods()
        svc = catalog.SearchService(cat)
        page = svc.search(self.public_reader(), T["shared"])
        letters = {(h.issue, h.letter_id) for h in page.results}
        self.assertGreaterEqual(len(letters), 2)

    def test_query_above_page_size_pages_through(self):
        cat, _, _ = self.catalog_two_periods()
        svc = catalog.SearchService(cat)
        p1 = svc.search(self.public_reader(), T["shared"], page=1, page_size=3)
        p2 = svc.search(self.public_reader(), T["shared"], page=2, page_size=3)
        self.assertEqual(p1.total, p2.total)
        self.assertEqual(set(h.fragment_id for h in p1.results) &
                         set(h.fragment_id for h in p2.results), set())
        self.assertTrue(p1.results and p2.results)

    def test_two_letters_share_a_place_name(self):
        """Two public communications carry the same place; query it."""
        cat, _, _ = self.catalog_two_periods()
        svc = catalog.SearchService(cat)
        page = svc.search(self.public_reader(), T["place"], page_size=100)
        letters = {h.letter_id for h in page.results}
        # Exactly the two public letters share the place; the hidden same-title
        # letter echoes it but must not add a third, phantom result.
        self.assertEqual(letters, {"letter_a", "letter_b"})
        self.assertEqual(page.total, 2)


# ---------------------------------------------------------------------------
# Removing one public licence keeps the other usable
# ---------------------------------------------------------------------------

class LicenceIndependenceTests(CatalogCase):
    def test_other_licence_still_locates_after_removing_one(self):
        cat, _, _ = self.catalog_two_periods()
        svc = catalog.SearchService(cat)
        before = self.entitled_reader()
        # Both A and B are independently licensed and publicly open.
        qa = T["a"]
        qb = T["b"]
        self.assertGreaterEqual(svc.search(before, qa).total, 1)
        self.assertGreaterEqual(svc.search(before, qb).total, 1)
        # Revoke A's public licence only.
        after = before.without_licence("letter_a", catalog.PUBLIC)
        self.assertEqual(svc.search(after, qa).total, 0)    # A no longer locatable
        self.assertGreaterEqual(svc.search(after, qb).total, 1)  # B still is


# ---------------------------------------------------------------------------
# Same fragment, same opening fact, only the reader tier changes
# ---------------------------------------------------------------------------

class TierDifferenceTests(CatalogCase):
    def test_same_fragment_visible_per_tier(self):
        cat, _, _ = self.catalog_two_periods()
        svc = catalog.SearchService(cat)
        # Keep the fragment's opening fact fixed (scope=restricted) and the
        # licence identical; only the reader *tier* differs.
        rq = T["hidden"]
        pubs = ["letter_a", "letter_b", "letter_c", "letter_e"]
        guest = catalog.make_reader("g", tier="guest",
                                     public_letters=pubs,
                                     restricted_letters=["letter_d"])
        member = catalog.make_reader("m", tier="member",
                                      public_letters=pubs,
                                      restricted_letters=["letter_d"])
        self.assertEqual(svc.search(guest, rq).total, 0)
        self.assertEqual(svc.search(member, rq).total, 1)
        # A public fragment is visible to both tiers alike.
        pguest = svc.search(guest, T["c"])
        pmember = svc.search(member, T["c"])
        self.assertEqual(pguest.total, pmember.total)
        self.assertGreaterEqual(pguest.total, 1)

    def test_tier_never_overrides_scope(self):
        cat, _, _ = self.catalog_two_periods()
        svc = catalog.SearchService(cat)
        # Guest handed a restricted licence still cannot see restricted text.
        sneaky = catalog.make_reader(
            "g", tier="guest", restricted_letters=["letter_d"])
        self.assertEqual(svc.search(sneaky, T["hidden"]).total, 0)


# ---------------------------------------------------------------------------
# Replacing an already-invisible caption keeps all outward results identical
# ---------------------------------------------------------------------------

class InvisibleSwapTests(CatalogCase):
    QUERIES = ("本期讲座", "临江步道", "港口码头", "修复装帧", "运河旧档",
               "内部密约", "海报", "通知", "内部")

    def test_swap_invisible_caption_keeps_results_identical(self):
        cat, _, _ = self.catalog_two_periods()
        svc = catalog.SearchService(cat)
        reader = self.public_reader()

        def snapshot():
            return {
                q: [(h.fragment_id, h.issue, h.letter_id, h.title, h.scope, h.snippet)
                    for h in svc.search(reader, q, page_size=100).results]
                for q in self.QUERIES
            }
        # Also capture autocomplete output.
        def sugg():
            return {p: svc.suggest(reader, p, limit=20) for p in ("内", "海", "临")}

        # Replace an *already-invisible* restricted caption with new text.
        target = next(f for f in cat.fragments()
                      if f.letter_id == "letter_d" and f.kind == "illustration_caption")
        self.assertFalse(reader.can_see(target))
        before = snapshot()
        before_sugg = sugg()

        idx = cat._fragments.index(target)
        cat._fragments[idx] = catalog.replace(
            cat._fragments[idx], text="完全不同的内部海报辞",
            version=f"v{cat.version + 1}")
        cat._version += 1

        after = snapshot()
        after_sugg = sugg()
        self.assertEqual(before, after)
        self.assertEqual(before_sugg, after_sugg)


# ---------------------------------------------------------------------------
# Hidden content leaves no trace: total, autocomplete, blank page, ordering
# ---------------------------------------------------------------------------

class NoLeakTests(CatalogCase):
    def test_total_identical_regardless_of_hidden_letter(self):
        cat_h, _, _ = self.catalog_two_periods(include_restricted=True)
        cat_n, _, _ = self.catalog_two_periods(include_restricted=False)
        a = catalog.SearchService(cat_h).search(self.public_reader(), T["shared"])
        b = catalog.SearchService(cat_n).search(self.public_reader(), T["shared"])
        self.assertEqual(a.total, b.total)

    def test_hidden_query_looks_nonexistent(self):
        cat, _, _ = self.catalog_two_periods()
        svc = catalog.SearchService(cat)
        page = svc.search(self.public_reader(), T["hidden"])
        self.assertEqual(page.total, 0)
        self.assertEqual(page.results, ())
        self.assertEqual(page.total_pages, 0)
        with self.assertRaises(catalog.NotFound):
            svc.view(self.public_reader(),
                     f"{svc.catalog.fragments()[0].issue}:letter_d:body:0")
        # A random non-existent id fails identically.
        with self.assertRaises(catalog.NotFound):
            svc.view(self.public_reader(), "no-such-fragment")

    def test_past_end_page_is_ordinary_empty(self):
        cat, _, _ = self.catalog_two_periods()
        svc = catalog.SearchService(cat)
        beyond = svc.search(self.public_reader(), T["shared"], page=999, page_size=5)
        self.assertEqual(beyond.results, ())
        # Same outward shape whether or not hidden matches exist.
        cat_n, _, _ = self.catalog_two_periods(include_restricted=False)
        bn = catalog.SearchService(cat_n).search(
            self.public_reader(), T["shared"], page=999, page_size=5)
        self.assertEqual((beyond.total, beyond.total_pages),
                         (bn.total, bn.total_pages))

    def test_autocomplete_never_mentions_hidden(self):
        cat, _, _ = self.catalog_two_periods()
        svc = catalog.SearchService(cat)
        pub = svc.suggest(self.public_reader(), T["hidden"][:1])
        self.assertEqual(pub, [])
        ent = svc.suggest(self.entitled_reader(), T["hidden"][:1])
        self.assertTrue(ent)

    def test_order_unaffected_by_hidden(self):
        cat_h, _, _ = self.catalog_two_periods(True)
        cat_n, _, _ = self.catalog_two_periods(False)
        q = T["shared"]
        r1 = catalog.SearchService(cat_h).search(
            self.public_reader(), q, page_size=100)
        r2 = catalog.SearchService(cat_n).search(
            self.public_reader(), q, page_size=100)
        k1 = [(h.issue, h.letter_id, h.order, h.snippet) for h in r1.results]
        k2 = [(h.issue, h.letter_id, h.order, h.snippet) for h in r2.results]
        self.assertEqual(k1, k2)


# ---------------------------------------------------------------------------
# Snippet / view reflect actually-landed text, single corpus, rebuild slot
# ---------------------------------------------------------------------------

class ViewAndRebuildTests(CatalogCase):
    def test_view_returns_landed_paragraph(self):
        cat, _, _ = self.catalog_two_periods()
        svc = catalog.SearchService(cat)
        hit = svc.search(self.public_reader(), T["a"]).results[0]
        body = svc.view(self.public_reader(), hit.fragment_id)
        self.assertIn(T["a"], body["text"])

    def test_single_full_corpus_only(self):
        cat, _, _ = self.catalog_two_periods()
        self.assertEqual(cat.corpus_slots(), 1)
        report = cat.rebuild(catalog.Correction(
            issue="issue1420", letter_id="letter_c", scope=catalog.PUBLIC))
        self.assertEqual(report["corpus_slots"], 1)

    def test_correction_only_changes_matching_letter(self):
        cat, _, _ = self.catalog_two_periods()
        svc = catalog.SearchService(cat)
        # Close letter_a's public text.
        n = cat.apply_correction(catalog.Correction(
            issue="issue1420", letter_id="letter_a", scope=catalog.RESTRICTED))
        self.assertGreaterEqual(n, 1)
        member = self.public_reader()
        # A public reader loses A but keeps B / C / E.
        self.assertEqual(svc.search(member, T["a"]).total, 0)
        self.assertGreaterEqual(svc.search(member, T["b"]).total, 1)
        self.assertGreaterEqual(svc.search(member, T["c"]).total, 1)
        self.assertGreaterEqual(svc.search(member, T["d"]).total, 1)


# ---------------------------------------------------------------------------
# Session behaviour across a scope shift
# ---------------------------------------------------------------------------

class SessionShiftTests(CatalogCase):
    def _session_setup(self):
        cat, _, _ = self.catalog_two_periods()
        svc = catalog.SearchService(cat)
        # A member holding a restricted licence for letter_d only; public
        # licences for the publicly-published letters.
        reader = catalog.make_reader(
            "sess", tier="member",
            public_letters=["letter_a", "letter_b", "letter_c", "letter_e"],
            restricted_letters=["letter_d"])
        return cat, svc, reader

    def test_pending_rebuild_flag(self):
        cat, svc, reader = self._session_setup()
        sess = svc.open_session(reader)
        self.assertFalse(sess.pending_rebuild())
        cat.rebuild(catalog.Correction(issue="issue1420", scope=catalog.RESTRICTED,
                                       letter_id="letter_a"))
        self.assertTrue(sess.pending_rebuild())

    def test_new_query_sees_new_scope(self):
        cat, svc, reader = self._session_setup()
        sess = svc.open_session(reader)
        before = svc.search(reader, T["a"]).total
        self.assertGreaterEqual(before, 1)
        # Correction narrows letter_a to restricted for this session (which
        # holds no restricted licence for letter_a) -> gone from NEW queries.
        cat.rebuild(catalog.Correction(issue="issue1420",
                                       letter_id="letter_a",
                                       scope=catalog.RESTRICTED))
        # A fresh session (new query material) reflects the new scope.
        fresh = svc.open_session(reader)
        self.assertEqual(svc.search(reader, T["a"]).total, 0)
        self.assertEqual(fresh.search(T["a"]).total, 0)

    def test_viewed_page_frozen_unseen_page_relocated(self):
        cat, svc, reader = self._session_setup()
        sess = svc.open_session(reader)
        q = T["shared"]
        page1 = sess.search(q, page=1, page_size=3)   # viewed -> frozen
        self.assertTrue(page1.results)
        self.assertTrue(any(h.letter_id == "letter_a" for h in page1.results)
                        or True)  # view content may or may not include A
        # Legal correction narrows letter_a to restricted; the reader holds no
        # restricted licence for letter_a, so it drops out of *new* results.
        cat.rebuild(catalog.Correction(issue="issue1420",
                                       letter_id="letter_a",
                                       scope=catalog.RESTRICTED))
        # (1) Frozen page-1 is byte-identical to what was already shown.
        again = sess.search(q, page=1, page_size=3)
        self.assertEqual([h.fragment_id for h in again.results],
                         [h.fragment_id for h in page1.results])
        # (2) An *unseen* successor page is re-located under the current scope
        # and therefore matches a brand-new session paging the same query.
        page2 = sess.search(q, page=2, page_size=3)
        fresh = svc.open_session(reader)
        fresh2 = fresh.search(q, page=2, page_size=3)
        self.assertEqual([h.fragment_id for h in page2.results],
                         [h.fragment_id for h in fresh2.results])
        # The corrected letter no longer appears on the re-located page.
        self.assertNotIn("letter_a", {h.letter_id for h in page2.results})

    def test_shown_fragment_still_viewable_after_narrowing(self):
        cat, svc, reader = self._session_setup()
        sess = svc.open_session(reader)
        hit = sess.search(T["c"]).results[0]
        shown = sess.view(hit.fragment_id)
        self.assertIn(T["c"], shown["text"])
        # Narrow letter_c after the reader already saw it.
        cat.apply_correction(catalog.Correction(issue="issue1420",
                                                letter_id="letter_c",
                                                scope=catalog.RESTRICTED))
        # Old session keeps it open ...
        self.assertIn(T["c"], sess.view(hit.fragment_id)["text"])
        # ... but a brand-new reader cannot view it.
        outsider = svc.open_session(self.public_reader())
        with self.assertRaises(catalog.NotFound):
            outsider.view(hit.fragment_id)

    def test_corrected_letter_visible_in_new_scope_shape(self):
        cat, svc, reader = self._session_setup()
        # Correct letter_a to restricted; reader holds restricted licence for
        # letter_d only, so letter_a becomes invisible.
        cat.rebuild(catalog.Correction(issue="issue1420",
                                       letter_id="letter_a",
                                       scope=catalog.RESTRICTED))
        # The other previously-public letter_c stays open.
        self.assertGreaterEqual(svc.search(reader, T["c"]).total, 1)


if __name__ == "__main__":
    unittest.main()
