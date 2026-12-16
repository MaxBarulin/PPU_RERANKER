import json
import time

from fastapi.testclient import TestClient

from ppu.commission import Commission, evaluate, payload
from ppu.index import build_index
from ppu.judge import Judge
from ppu.llm import LLMRequestError
from ppu.web import app as web
from test_search import REGISTRY, fake_embed


class LocalModel:
    model = "test"
    base_url = "http://127.0.0.1:8003/v1"
    extra_body = {}

    def __init__(self):
        self.calls = []

    def json(self, system, user, **kwargs):
        body = json.loads(user)
        self.calls.append(body)
        if "comparisons" in body:
            return {"summary": "Решающим аналогом стало [П5]."}
        return {"v": "повтор", "why": "Одинаковое решение"}


def item(name, count=1):
    return {"name": name, "texts": {}, "candidates": [
        {"id": f"sql:{i}", "reg_no": 500 + i, "name": str(i), "texts": {}} for i in range(count)]}


def wait_for_queue(queue):
    deadline = time.monotonic() + 5
    while queue.snapshot()["active"] and time.monotonic() < deadline:
        time.sleep(0.01)
    assert not queue.snapshot()["active"]
    return queue.snapshot()


def test_individual_checks_and_cache(tmp_path):
    model = LocalModel()
    judge = Judge(model)
    queue = Commission()
    key, = queue.prepare([item("Проверка", 6)], judge, tmp_path)
    queue.enqueue(key)
    result = wait_for_queue(queue)["states"][key]["result"]
    assert len(model.calls) == 7 and len(model.calls[-1]["comparisons"]) == 6
    assert result["summary"] == "Решающим аналогом стало ППУ № 504."
    assert "sql:" not in json.dumps(model.calls)
    comparison = model.calls[-1]["comparisons"][4]
    assert comparison["оценка"] == "повтор"
    assert not {"code", "relation"} & comparison.keys()
    assert result["decisions"]["sql:4"]["code"] == "dup"
    assert len(result["decisions"]) == 6 and result["uniqueness"] == 0.05
    restarted = Commission()
    restarted.prepare([item("Проверка", 6)], judge, tmp_path)
    assert restarted.snapshot()["done"] == 1 and len(model.calls) == 7
    changed = item("Проверка", 6)
    changed["candidates"][0]["texts"]["result"] = "Новый результат"
    changed_key, = restarted.prepare([changed], judge, tmp_path)
    assert restarted.snapshot()["states"][changed_key]["status"] == "idle"
    restarted.enqueue(changed_key)
    assert wait_for_queue(restarted)["done"] == 1 and len(model.calls) == 14


def test_partial_response_and_retry(tmp_path, monkeypatch):
    model = LocalModel()
    queue = Commission()
    with monkeypatch.context() as patch:
        patch.setattr(model, "json", lambda *args, **kwargs: {"summary": "Вывод", "items": []})
        key, = queue.prepare([item("Тест")], Judge(model), tmp_path)
        queue.enqueue(key)
        assert wait_for_queue(queue)["errors"] == 1
        assert not list(tmp_path.glob("*.json"))
    queue.enqueue(key)
    assert wait_for_queue(queue)["done"] == 1


def test_manual_priority_and_rebuild(tmp_path):
    model = LocalModel()
    queue = Commission()
    with queue.manual():
        old, = queue.prepare([item("Старая заявка")], Judge(model), tmp_path)
        queue.enqueue(old)
        keys = queue.prepare([item("Первая"), item("Вторая"), item("Вторая")], Judge(model), tmp_path)
        assert not queue.snapshot()["active"]
        queue.enqueue(keys[2])
        queue.enqueue(keys[2])
        assert not model.calls
    snapshot = wait_for_queue(queue)
    assert [snapshot["states"][key]["status"] for key in keys] == ["idle", "idle", "done"]
    assert [call["query"]["name"] for call in model.calls] == ["Вторая"]


def test_review_api_startup_and_external_endpoint(tmp_path, monkeypatch):
    model = LocalModel()
    queue = Commission()
    index = build_index([dict(REGISTRY[0], status="На рассмотрении"), REGISTRY[1]], fake_embed)
    monkeypatch.setattr(web, "commission", queue)
    monkeypatch.setattr(web, "engine", lambda: (index, fake_embed))
    monkeypatch.setattr(web, "judge", lambda: Judge(model))
    monkeypatch.setenv("PPU_INDEX", str(tmp_path / "index"))
    monkeypatch.setenv("LLM_BASE_URL", model.base_url)
    with TestClient(web.app) as client:
        assert not queue.snapshot()["active"]
        row, = client.get("/api/review").json()
        key = row["review_key"]
        status = client.get("/api/review/status").json()
        assert status["states"][key]["status"] == "idle"
        assert not model.calls
        assert client.post("/api/review/retry").status_code == 404
        assert client.post(f"/api/review/{key}/judge").is_success
        status = wait_for_queue(queue)
        assert status["states"][key]["result"]["verdict"] == "repeat"
        assert client.post(f"/api/review/{key}/judge").is_success
        assert wait_for_queue(queue)["done"] == 1
        assert len(model.calls) == 2
    monkeypatch.setenv("LLM_BASE_URL", "https://example.org/v1")
    with TestClient(web.app) as client:
        assert "review_key" not in client.get("/api/review").json()[0]
        assert client.get("/api/review/status").json()["total"] == 0
        assert len(model.calls) == 2


def test_russian_references_with_duplicate_and_missing_numbers():
    proposal = item("Проверка", 3)
    first, second, third = proposal["candidates"]
    first.update(reg_no=42, name="Станок")
    second.update(reg_no=42, name="Подставка")
    third.update(reg_no=None, name="Стул")

    def request(system, body):
        if "comparisons" in body:
            return {"summary": "[П2] - repeat. [П3] - alternative."}
        return {"[П3]": {"v": "другое решение", "why": "Другой способ"},
                "[П2]": {"v": "повтор", "why": "У [П2] то же решение"},
                "[П1]": {"v": "похоже", "why": "Только тема совпадает"}}[body["candidate"]["id"]]

    result = evaluate(payload(proposal), request)
    assert result["summary"] == ('ППУ № 42 «Подставка» - повтор. '
                                 'ППУ без рег. номера «Стул» - другое решение.')
    assert result["decisions"]["sql:1"]["why"] == "У ППУ № 42 «Подставка» то же решение"


def test_unverified_reference_uses_real_number():
    for bad in ("Совпадает с ППУ № 999", "Похож на [П99]", "Duplicate of sql:0", "Same solution as [П1]", "[П1] - duplicate of the proposal"):
        result = evaluate(payload(item("Тест", 2)), lambda *_: {
            "summary": bad, "v": "повтор", "why": "Одинаковое решение."})
        assert result["summary"] == "ППУ № 500 - повтор. Одинаковое решение."


def test_resume_after_failed_analog_and_summary(tmp_path):
    import threading

    reached = threading.Event()
    release = threading.Event()
    calls = []

    class Interrupted(LocalModel):
        def json(self, system, user, **kwargs):
            assert kwargs["max_tokens"] == 8192
            body = json.loads(user)
            marker = body.get("candidate", {}).get("id", "summary")
            calls.append(marker)
            if marker == "[П17]" and calls.count(marker) == 1:
                reached.set()
                assert release.wait(5)
                raise LLMRequestError("private", "Достигнут лимит токенов")
            if marker == "summary" and calls.count(marker) == 1:
                raise LLMRequestError("private", "Нет связи с LLM")
            return super().json(system, user, **kwargs)

    items = [item("Тест", 32)]
    judge = Judge(Interrupted())
    queue = Commission()
    key, = queue.prepare(items, judge, tmp_path)
    queue.enqueue(key)
    try:
        assert reached.wait(5)
        state = queue.snapshot()["states"][key]
        assert state["status"] == "running" and len(state["partial"]) == 16
        assert state["partial"]["sql:15"]["why"] == "Одинаковое решение"
    finally:
        release.set()
    failed = wait_for_queue(queue)["states"][key]
    assert failed["status"] == "error" and failed["message"] == "Достигнут лимит токенов"
    assert len(failed["partial"]) == 16
    restarted = Commission()
    restarted.prepare(items, judge, tmp_path)
    assert restarted.snapshot()["states"][key]["status"] == "paused"
    assert not restarted.snapshot()["active"]
    restarted.enqueue(key)
    state = wait_for_queue(restarted)["states"][key]
    assert state["status"] == "error" and len(state["partial"]) == 32
    restarted.enqueue(key)
    result = wait_for_queue(restarted)["states"][key]["result"]
    assert len(result["decisions"]) == 32
    assert calls == ([f"[П{i}]" for i in range(1, 18)] +
                     [f"[П{i}]" for i in range(17, 33)] + ["summary", "summary"])


def test_resume_29_of_32_with_numbered_rating(tmp_path):
    from ppu.commission import RETRY_RULES

    class StuckModel(LocalModel):
        def json(self, system, user, **kwargs):
            body = json.loads(user)
            if body.get("candidate", {}).get("id") == "[П30]":
                self.calls.append(body)
                if system == RETRY_RULES:
                    return {"v": 2, "why": "Предложен другой способ крепления"}
                return {"v": "не повтор", "why": "Другое крепление"}
            return super().json(system, user, **kwargs)

    model = StuckModel()
    judge = Judge(model)
    items = [item("Проверка", 32)]
    key, = Commission().prepare(items, judge, tmp_path)
    saved = {f"sql:{i}": {"relation": "far", "code": "diff", "why": "Разные задачи"}
             for i in range(29)}
    (tmp_path / (key + ".json")).write_text(json.dumps({"partial": saved}), encoding="utf-8")
    queue = Commission()
    queue.prepare(items, judge, tmp_path)
    queue.enqueue(key)
    result = wait_for_queue(queue)["states"][key]["result"]
    assert [c["candidate"]["id"] for c in model.calls[:-1]] == ["[П30]", "[П30]", "[П31]", "[П32]"]
    assert len(model.calls[-1]["comparisons"]) == 32
    assert result["decisions"]["sql:29"]["code"] == "alt"
    assert all(result["decisions"][k] == v for k, v in saved.items())


def test_ratings_are_unambiguous():
    from ppu.commission import rating_code
    assert rating_code("  «ДРУГОЕ   решение». ") == "alt"
    assert rating_code("Similar") == "sim"
    assert rating_code("dup") == "dup"
    assert rating_code(1) is None
    assert rating_code(True, numbered=True) is None
    assert rating_code("не повтор") is None
    assert rating_code("повтор или другое решение") is None
