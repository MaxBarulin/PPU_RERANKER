import zlib

import numpy as np

from ppu.index import build_index, load_index, save_index
from ppu.lexical import BM25, lemmas
from ppu.normalize import normalize_record
from ppu.search import make_query, search

DIM = 512


def fake_embed(texts):
    """Мешок лемм, захэшированный в вектор: похожие слова - похожие векторы."""
    out = np.zeros((len(texts), DIM), dtype=np.float32)
    for i, t in enumerate(texts):
        for lm in lemmas(t):
            out[i, zlib.crc32(lm.encode()) % DIM] += 1
    norms = np.linalg.norm(out, axis=1, keepdims=True)
    return out / np.where(norms == 0, 1, norms)


def rec(id_, name, before=None, after=None, proposal=None):
    return normalize_record({"id": id_, "name": name, "before": before, "after": after,
                             "proposal": proposal, "result": None})


REGISTRY = [
    rec("1", "Ручки для напильников",
        "Ручки напильников развалились, можно травмировать руки.",
        "Сделали деревянные ручки, работать безопасно.",
        "Изготовить деревянные ручки для напильников."),
    rec("2", "Звукоизоляция круговой виброустановки",
        "Повышенный уровень шума на участке №19 цеха 14016 от виброустановки.",
        "Приемлемый уровень шума.",
        "Установить звукопоглощающую перегородку."),
    rec("3", "Контейнер для хранения шаблонов"),
    rec("4", "Улучшение культуры пр-ва. Цех 26", "См.вложение", "См.вложение", "См.вложение"),
]


def test_lemmas_drop_stopwords_and_normalize():
    assert lemmas("Изготовили ручки для напильников") == ["изготовить", "ручка", "напильник"]


def test_bm25_prefers_matching_doc():
    bm = BM25([["ручка", "напильник"], ["шум", "виброустановка"], ["шаблон"]])
    s = bm.scores(["напильник"])
    assert s.argmax() == 0 and s[1] == s[2] == 0


def test_paraphrase_found_first():
    index = build_index(REGISTRY, fake_embed)
    q = make_query("Снижение шума от виброустановки",
                   before="Шумно работать рядом с виброустановкой, участок 19 цех 14016",
                   proposal="Поставить звукопоглощающую перегородку")
    res = search(index, q, fake_embed, top_k=3)
    assert res[0]["id"] == "2"
    assert res[0]["place"] == "same"
    assert set(res[0]["cos"]) == {"name", "full", "problem", "solution"}


def test_name_only_records_are_searchable():
    index = build_index(REGISTRY, fake_embed)
    q = make_query("Ящик для хранения шаблонов", before="Шаблоны лежат где попало")
    res = search(index, q, fake_embed, top_k=3)
    assert res[0]["id"] == "3"
    # у записи «только название» сравнение идёт по name и full
    assert set(res[0]["cos"]) == {"name", "full"}


def test_other_place_is_flagged():
    index = build_index(REGISTRY, fake_embed)
    res = search(index, make_query("Улучшение культуры производства. Цех 29"), fake_embed)
    top = res[0]
    assert top["id"] == "4" and top["place"] == "other"


def test_exclude_self_and_roundtrip(tmp_path):
    index = build_index(REGISTRY, fake_embed)
    save_index(index, tmp_path)
    loaded = load_index(tmp_path)
    res = search(loaded, loaded.records[0], fake_embed, exclude_ids=("1",))
    assert "1" not in {r["id"] for r in res}


def test_query_view_missing_in_whole_index():
    index = build_index([REGISTRY[2], REGISTRY[3]], fake_embed)  # ни у кого нет описания
    res = search(index, make_query("Хранение шаблонов", before="Нет места"), fake_embed)
    assert res[0]["id"] == "3"


def test_assess_repeat_and_unique():
    from ppu.assess import assess

    index = build_index(REGISTRY, fake_embed)
    dup = assess(index, REGISTRY[0], fake_embed)
    assert dup["verdict"] == "repeat" and dup["uniqueness"] == 0
    novel = assess(index, make_query("Автоматизация расчёта зарплаты в 1С"), fake_embed)
    assert novel["verdict"] == "unique" and novel["uniqueness"] == 1


def test_assess_alternative_same_problem_other_solution():
    from ppu.assess import assess

    index = build_index(REGISTRY, fake_embed)
    q = make_query("Ручки для напильников",
                   before="Ручки напильников развалились, можно травмировать руки.",
                   after="Закупили готовые пластиковые ручки у поставщика.",
                   proposal="Купить пластиковые ручки в магазине.")
    res = assess(index, q, fake_embed)
    assert res["candidates"][0]["id"] == "1"
    assert res["verdict"] == "alternative"


def test_assess_repeat_across_workshops():
    from ppu.assess import assess

    index = build_index(REGISTRY, fake_embed)
    res = assess(index, make_query("Улучшение культуры производства. Цех 29"), fake_embed)
    top = res["candidates"][0]
    assert top["id"] == "4" and top["relation"] == "repeat"
    assert res["verdict"] == "repeat"


def test_results_are_json_serializable():
    import json

    from ppu.assess import assess

    index = build_index(REGISTRY, fake_embed)
    res = assess(index, make_query("Ручки для напильников"), fake_embed)
    json.dumps(res, allow_nan=False)


def test_semantic_leader_without_shared_words_stays_on_top():
    # пересказ другими словами: первый по смыслу, по словам не найден вовсе;
    # 30 записей с общим словом не должны утопить его в общем рейтинге
    def embed(texts):
        out = np.zeros((len(texts), DIM), dtype=np.float32)
        for i, t in enumerate(texts):
            low = t.lower()
            if "ручк" in low or "рукоят" in low:
                out[i, 0] = 1
            else:
                n = int(low.split()[-1])
                c = 0.5 - 0.01 * n
                out[i, 0], out[i, n + 1] = c, (1 - c * c) ** 0.5
        return out

    registry = [rec("t", "Ручки для напильников")] \
        + [rec(f"w{n}", f"Шкаф для инструмента {n}") for n in range(30)]
    index = build_index(registry, embed)
    hits = search(index, make_query("Рукоятки инструмента"), embed, top_k=None)
    target = next(h for h in hits if h["id"] == "t")
    assert target["rank"] == {"dense": 1, "bm25": None}
    assert [h["id"] for h in hits].index("t") < 10


def _cand(id_, dense, rrf):
    return {"id": id_, "name": id_, "status": None, "effect": None, "completeness": "full",
            "entities": {}, "place": "unknown", "rrf": rrf, "dense": dense, "bm25": 0.0,
            "cos": {"full": dense}, "rank": {"dense": 1, "bm25": None}}


def test_near_miss_is_disputed_and_shown_first(monkeypatch):
    from ppu import assess as mod

    index = build_index(REGISTRY, fake_embed)
    q = make_query("Автоматизация расчёта зарплаты в 1С")
    near = mod.DEFAULT_CALIBRATION.with_text.similar - 0.01
    # самая близкая по смыслу - последняя по общему рейтингу поиска
    cands = [_cand("1", 0.50, 0.4), _cand("2", 0.45, 0.3), _cand("3", 0.40, 0.2), _cand("4", near, 0.1)]
    monkeypatch.setattr(mod, "search", lambda *a, **k: [dict(c) for c in cands])
    res = mod.assess(index, q, fake_embed, cal=mod.DEFAULT_CALIBRATION)
    assert res["verdict"] == "unique" and res["needs_llm"]
    assert [c["id"] for c in res["candidates"]] == ["4", "1", "2"]
    assert res["candidates"][0]["uncertain"] and res["candidates"][0]["relation"] == "far"

    cands[-1] = _cand("4", near - mod.NEAR_MISS, 0.1)
    res = mod.assess(index, q, fake_embed, cal=mod.DEFAULT_CALIBRATION)
    assert res["verdict"] == "unique" and not res["needs_llm"]
    assert res["candidates"][0]["id"] == "4"


def test_review_legacy_index_and_single_pending(tmp_path):
    import json
    from ppu.review import prepare_review

    record = dict(REGISTRY[0], status="На рассмотрении")
    index = build_index([record], fake_embed)
    save_index(index, tmp_path)
    (tmp_path / "review.json").unlink()
    (tmp_path / "meta.json").write_text(json.dumps({"count": 1}), encoding="utf-8")
    old = {}
    for field in ("name", "full", "problem", "solution"):
        source = "after" if field == "solution" else field
        old[field] = index.vectors[source]
        old[field + "_mask"] = index.masks[source]
    np.savez(tmp_path / "vectors.npz", **old)
    loaded = load_index(tmp_path)
    assert search(loaded, record, fake_embed)[0]["id"] == record["id"]
    item, = prepare_review(loaded)["items"]
    assert item["candidates"] == []
    assert item["verdict"] == "unique"


def test_cached_department_match_is_shown_as_repeat(tmp_path):
    from ppu.review import prepare_review

    index = build_index([dict(REGISTRY[0], status="На рассмотрении"), REGISTRY[1]], fake_embed)
    item, = prepare_review(index)["items"]
    item["verdict"] = item["candidates"][0]["relation"] = "other_place"
    item["uniqueness"] = 0.14
    save_index(index, tmp_path)
    loaded, = prepare_review(load_index(tmp_path))["items"]
    assert loaded["verdict"] == loaded["candidates"][0]["relation"] == "repeat"
    assert loaded["uniqueness"] == 0.14


def test_review_recovers_all_32_matches_from_truncated_cache():
    from ppu.review import prepare_review

    records = [dict(REGISTRY[0], id=str(i), status="Реализовано") for i in range(33)]
    records[0]["status"] = "На рассмотрении"
    index = build_index(records, fake_embed)
    row, = prepare_review(index)["items"]
    assert row["close"] == 32
    row["candidates"] = row["candidates"][:20]
    restored, = prepare_review(index)["items"]
    assert {c["id"] for c in restored["candidates"]} == {str(i) for i in range(1, 33)}
