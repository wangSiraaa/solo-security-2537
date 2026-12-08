"""Cross-period catalogue proof harness.

Runs the whole catalogue story against two sealed periods and prints a report
that is checkable from the *same* ordinary requests and correction events:

1. positive hits spanning two published periods (and two distinct letters),
2. removing one public licence: the other public fragment still locates,
3. fixed opening fact (scope=restricted), only reader tier changes ->
   guest sees nothing, member sees it,
4. swapping an already-invisible caption -> all outward results identical,
5. a same-name restricted letter leaves no trace: totals, autocomplete,
   blank page and ordering all match a corpus without it,
6. single full corpus + in-place rebuild; old-session behaviour across a
   legal correction (frozen viewed page, re-located unseen page, narrowed
   new queries, still-open already-shown paragraph).

Usage:  python3 -m tools.catalog_proof
"""

from __future__ import annotations

import tempfile
from pathlib import Path

from reading_room import catalog
from reading_room.edition import seal_issue
from reading_room.fixtures import (
    CATALOG_TOKENS as T,
    build_catalog_mailbox,
    catalog_issue_d,
    write_station,
)
from reading_room.supply import SupplyStation
from reading_room.wire import parse_mailbox

PUBS = ["letter_a", "letter_b", "letter_c", "letter_e"]


def _seal(raw, root, i):
    write_station(root / "station")
    with SupplyStation(root / "station", root / f"log{i}") as st:
        ed = seal_issue(parse_mailbox(raw), root / f"ed{i}", base_url=st.base_url)
        sub = [p for p in st.log.paths() if p.startswith("/sub/")]
        assert not sub, sub
    return ed


def _build(work, include_restricted=True):
    ed1 = _seal(build_catalog_mailbox(include_restricted), work / "p1", 1)
    ed2 = _seal(catalog_issue_d(), work / "p2", 2)
    cat = catalog.Catalog()
    cat.add_edition(ed1)
    cat.add_edition(ed2)
    return cat, ed1, ed2


def report():
    lines = []
    work = Path(tempfile.mkdtemp(prefix="rr-cat-proof-"))
    try:
        cat, ed1, ed2 = _build(work)
        svc = catalog.SearchService(cat)
        member = catalog.make_reader("member", tier="member", public_letters=PUBS)
        guest = catalog.make_reader("guest", tier="guest", public_letters=PUBS)
        ent = catalog.make_reader("ent", tier="librarian",
                                  public_letters=PUBS,
                                  restricted_letters=["letter_d"])

        lines.append("## 1. 跨期正例（至少命中两封已公开材料）")
        page = svc.search(member, T["shared"], page_size=50)
        issues = sorted({h.issue for h in page.results})
        letters = sorted({h.letter_id for h in page.results})
        lines.append(f"  查询 {T['shared']!r}: 命中 {page.total} 段；期={issues}；信={letters}")
        assert len(issues) >= 2 and len(letters) >= 2

        # The opening question: two communications share one place name.
        place = svc.search(member, T["place"], page_size=50)
        place_letters = sorted({h.letter_id for h in place.results})
        lines.append(
            f"  同一地名 {T['place']!r}: 命中 {place.total} 段，来自信 {place_letters}"
            "（同名受限来信虽也提到该地名，但不产生多余结果）"
        )
        assert place_letters == ["letter_a", "letter_b"]
        assert place.total == 2

        lines.append("")
        lines.append("## 2. 拿掉一项公开许可，另一项仍能定位")
        before_a = svc.search(ent, T["a"]).total
        before_b = svc.search(ent, T["b"]).total
        after = ent.without_licence("letter_a", catalog.PUBLIC)
        lines.append(f"  撤掉甲公开许可前：甲={before_a} 乙={before_b}")
        lines.append(f"  撤掉后：甲={svc.search(after, T['a']).total} "
                     f"乙={svc.search(after, T['b']).total}")
        assert before_a >= 1 and before_b >= 1
        assert svc.search(after, T["a"]).total == 0
        assert svc.search(after, T["b"]).total >= 1

        lines.append("")
        lines.append("## 3. 固定开放事实（scope=restricted），只换读者等级")
        g = svc.search(guest, T["hidden"]).total
        lic_member = catalog.make_reader(
            "m2", tier="member", public_letters=PUBS,
            restricted_letters=["letter_d"])
        lic_librarian = catalog.make_reader(
            "l2", tier="librarian", public_letters=PUBS,
            restricted_letters=["letter_d"])
        m = svc.search(lic_member, T["hidden"]).total
        lib = svc.search(lic_librarian, T["hidden"]).total
        lines.append(f"  同一受限片段、同一许可：guest 等级={g}；member 等级={m}")
        lines.append(f"  再升到 librarian 等级={lib}（同片段，仅等级不同）")
        assert g == 0 and m == 1 and lib == 1

        lines.append("")
        lines.append("## 4. 替换一条本来就不可见的说明 -> 对外结果不变")
        target = next(f for f in cat.fragments()
                      if f.letter_id == "letter_d" and f.kind == "illustration_caption")
        assert not member.can_see(target)

        def snap(service, reader):
            return {q: [(h.fragment_id, h.scope, h.snippet)
                        for h in service.search(reader, q, page_size=100).results]
                    for q in (T["shared"], T["a"], T["hidden"], "海报")}

        before = snap(svc, member)
        idx = cat._fragments.index(target)
        cat._fragments[idx] = catalog.replace(
            cat._fragments[idx], text="完全不同的内部海报辞",
            version=f"v{cat.version + 1}")
        cat._version += 1
        after4 = snap(svc, member)
        lines.append(f"  对外搜索结果仍相同：{before == after4}")
        assert before == after4

        lines.append("")
        lines.append("## 5. 同名受限来信不留痕（总数/补全/空白页/顺序）")
        cat_n, _, _ = _build(work / "nohidden", include_restricted=False)
        svc_n = catalog.SearchService(cat_n)
        a = svc.search(member, T["shared"], page_size=100)
        b = svc_n.search(member, T["shared"], page_size=100)
        same_total = a.total == b.total
        same_order = [(h.issue, h.letter_id, h.order) for h in a.results] == \
                     [(h.issue, h.letter_id, h.order) for h in b.results]
        sugg_a = svc.suggest(member, "内")
        hidden_q = svc.search(member, T["hidden"])
        lines.append(f"  有/无同名受限来信，总数相同={same_total}；顺序相同={same_order}")
        lines.append(f"  受限查询对外可见段数={hidden_q.total}；补全“内”={sugg_a}")
        assert same_total and same_order and hidden_q.total == 0 and sugg_a == []

        lines.append("")
        lines.append("## 6. 单套全量语料 + 就地重建 + 老会话跨班会行为")
        assert cat.corpus_slots() == 1
        sess = svc.open_session(member)
        p1 = sess.search(T["shared"], page=1, page_size=3)
        assert sess.pending_rebuild() is False
        rep = cat.rebuild(catalog.Correction(
            issue="issue1420", letter_id="letter_a", scope=catalog.RESTRICTED))
        lines.append(f"  重建报告：{rep}（整套检索空间恒为 {cat.corpus_slots()}）")
        assert rep["corpus_slots"] == 1
        assert sess.pending_rebuild() is True
        # viewed page stays frozen
        again = sess.search(T["shared"], page=1, page_size=3)
        frozen = [h.fragment_id for h in again.results] == \
                 [h.fragment_id for h in p1.results]
        # unseen successor page relocates to current scope == fresh session
        p2 = sess.search(T["shared"], page=2, page_size=3)
        fresh2 = svc.open_session(member).search(T["shared"], page=2, page_size=3)
        relocated = [h.fragment_id for h in p2.results] == \
                    [h.fragment_id for h in fresh2.results]
        # new query reflects new scope
        new_a = svc.search(member, T["a"]).total
        lines.append(f"  已看过页冻结={frozen}；未见后继页按当前范围重定位={relocated}")
        lines.append(f"  改权后新查询甲可见段数={new_a}")
        assert frozen and relocated and new_a == 0
        # letter_c (untouched by the correction) remains open in a new query.
        assert svc.search(member, T["c"]).total >= 1

        return "\n".join(lines)
    finally:
        import shutil
        shutil.rmtree(work, ignore_errors=True)


def main():
    print(report())


if __name__ == "__main__":
    main()
