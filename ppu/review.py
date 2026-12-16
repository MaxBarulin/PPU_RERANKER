"""Готовые проверки заявок из последней выгрузки реестра."""
from dataclasses import asdict

from .assess import active_calibration, assess
from .index import Index


def prepare_review(index: Index, progress=None) -> dict:
    cal = active_calibration()
    # Старые обзоры могли хранить только первые 20 из найденных аналогов.
    if (index.review is not None and index.review["thresholds"] == asdict(cal)
            and all(r["close"] <= len(r["candidates"]) for r in index.review["items"])):
        return index.review

    pending = [i for i, r in enumerate(index.records)
               if (r.get("status") or "").strip().casefold() == "на рассмотрении"]
    items = []
    for done, i in enumerate(pending, 1):
        rec = index.records[i]
        result = assess(index, rec, None, query_index=i, exclude_ids=(rec["id"],), cal=cal)
        items.append({
            "reg_no": rec.get("reg_no"),
            "date": rec.get("date_submitted"),
            "name": rec.get("name_clean") or rec.get("name"),
            "texts": {f: rec.get(f + "_clean") for f in ("before", "after", "proposal", "result")},
            "verdict": result["verdict"],
            "uniqueness": result["uniqueness"],
            "uncertain": result["needs_llm"],
            "close": result["topic"]["close"],
            "candidates": result["candidates"],
        })
        if progress:
            progress(stage="Проверка ППУ на рассмотрении", done=done, total=len(pending))
    items.sort(key=lambda item: item["uniqueness"])
    index.review = {"thresholds": asdict(cal), "items": items}
    return index.review
