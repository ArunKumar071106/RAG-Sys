"""Signing in (name + mobile number, saved to Excel), the admin panel's API, the dashboard, and answers
the admin writes for unanswered questions going through chunking and indexing like website pages."""

import shutil
import time

import pytest
from fastapi.testclient import TestClient

from tests.conftest import make_settings
from rag.admin_answers import AnswerStore, answer_chunks, merge_answer_chunks
from rag.api.app import create_app
from rag.users import InvalidUser, UserStore, clean_name, clean_phone

ADMIN = {"Authorization": "Bearer admin-secret"}


def test_names_and_mobile_numbers_are_checked():
    for typed in ("9876512340", "+91 98765-12340", "09876512340", "919876512340", "0091 98765 12340"):
        assert clean_phone(typed) == "+91 9876512340"
    assert clean_phone("+971 50 123 9876") == "+971 501239876" and clean_phone("+65 9123 8877") == "+65 91238877"
    assert clean_name("  Arun   Kumar ") == "Arun Kumar" and clean_name("அருண் குமார்") == "அருண் குமார்"
    for bad in ("12345", "1234567890", "98765 4321a", "+971 98765 12340", "+999 123456789", "",
                "9999999999", "9876543210", "91234 56789", "9898989898", "7000000000"):  # made up
        with pytest.raises(InvalidUser):
            clean_phone(bad)
    for bad in ("A", "R2D2", "<script>"):
        with pytest.raises(InvalidUser) as wrong:
            clean_name(bad)
        assert (wrong.value.field, wrong.value.reason) == ("name", "letters")


@pytest.mark.parametrize("name", [
    "asdfgh", "qwerty", "Asdf Jkl", "hjkjhk", "aaaa", "xxx", "hahaha", "sdkjfh", "dfgdfg", "zxcv", "abc", "abcd", "lkjhg", "ababab",
    "test", "Test User", "hello", "my name", "student", "Nothing", "admission", "good morning", "CSE", "nil", "Mr", "KRS", "a b c",
    "மாணவர்", "ககககக"])
def test_random_words_are_not_names(name):
    with pytest.raises(InvalidUser) as wrong:
        clean_name(name)
    assert wrong.value.field == "name" and wrong.value.reason == "random"


@pytest.mark.parametrize("name", [
    "Om", "Sri", "Jo", "Arun K", "K.R. Selvam", "S Priya", "Mr. Arun", "Md Iqbal", "Taqdeer", "Ponmani Raja", "Ponmeena", "Lakshmi",
    "Jyothsna", "Harshpreet", "Krishnchand", "Sathyamoorthy", "Muthulakshmi", "Armstrong", "Goldschmidt", "Anna-Maria D'Souza",
    "Venkatanarasimharajuvaripeta", "Annan", "Baba", "Zoë", "Kuzhali", "Nguyen", "Baby", "Sunny", "Angel", "Joy", "ஸ்ரீ", "பிரியா", "मीरा"])
def test_real_names_are_accepted(name):
    assert clean_name(name) == name


def test_numbers_saved_before_the_country_codes_get_one_and_stay_the_same_visitor(tmp_path):
    from openpyxl import load_workbook

    store = UserStore(tmp_path)
    old_id = store.user_id("9876512340")
    book, sheet = store._open()
    sheet.append(["Arun", "9876512340", "2026-12-01 10:00", "2026-12-01 10:00", 1, 3, old_id])
    store._save(book)
    assert store.register("Meena", "+971 50 123 9876")["user_id"] != old_id
    assert store.register("Arun", "98765 12340")["user_id"] == old_id
    rows = list(load_workbook(store.path).active.values)[1:]
    assert [row[1] for row in rows] == ["+91 9876512340", "+971 501239876"] and rows[0][4:6] == (2, 3)


def test_visitors_are_saved_in_excel_and_tokens_cannot_be_made_up(tmp_path):
    from openpyxl import load_workbook

    store = UserStore(tmp_path)
    first = store.register("Arun Kumar", "9876512340")
    again = store.register("Arun K", "+91 98765 12340")  # the same phone: the same visitor
    store.asked(first["user_id"])
    assert first["user_id"] == again["user_id"] and store.verify(first["token"]) == first["user_id"]
    assert store.verify(first["user_id"] + ".0000") is None and store.verify("anything") is None
    rows = list(load_workbook(store.path).active.values)
    assert rows[0][:6] == ("Name", "Phone", "First visit", "Last visit", "Visits", "Questions asked")
    assert rows[1][0] == "Arun K" and rows[1][1] == "+91 9876512340" and rows[1][4] == 2 and rows[1][5] == 1
    assert store.count() == 1


def test_chatting_needs_signing_in(pipeline, services):
    settings = pipeline.settings.model_copy(update={"login_required": True, "data_dir": pipeline.settings.data_dir})
    with TestClient(create_app(settings, services=services)) as client:
        assert client.post("/api/chat", json={"message": "hostel"}).status_code == 401
        bad = client.post("/api/users", json={"name": "Arun", "phone": "12345"})
        assert bad.status_code == 422 and "mobile number" in bad.json()["detail"] and bad.json()["field"] == "phone"
        assert client.post("/api/users", json={"name": "asdfgh", "phone": "9876512340"}).json()["reason"] == "random"
        token = client.post("/api/users", json={"name": "Arun", "phone": "9876512340"}).json()["token"]
        assert client.post("/api/chat", json={"message": "hostel"}, headers={"X-Arivazhai-User": token}).status_code == 200
        assert client.post("/api/chat", json={"message": "hostel"}, headers={"X-Arivazhai-User": "x.y"}).status_code == 401


def test_admin_pages_need_the_admin_password(pipeline, services):
    settings = pipeline.settings.model_copy(update={"admin_token": "admin-secret"})
    with TestClient(create_app(settings, services=services)) as client:
        for path in ("/api/admin/check", "/api/admin/dashboard", "/api/admin/answers", "/api/admin/users.xlsx"):
            assert client.get(path).status_code == 401
            assert client.get(path, headers={"Authorization": "Bearer wrong"}).status_code == 401
        assert client.get("/api/admin/check", headers=ADMIN).json() == {"ok": True}
        # the Excel file and the admin folder are never served as files
        assert client.get("/data/admin/users.xlsx").status_code == 404


def test_dashboard_counts_questions_and_their_times(pipeline, services):
    settings = pipeline.settings.model_copy(update={"admin_token": "admin-secret"})
    with TestClient(create_app(settings, services=services)) as client:
        for question in ("Is there a hostel?", "is there a HOSTEL", "zzqx wvvy plorp"):
            client.post("/api/chat", json={"message": question})
        board = client.get("/api/admin/dashboard", headers=ADMIN).json()
    assert board["totals"]["questions"] >= 3 and board["totals"]["today"] >= 3
    top = {row["key"]: row["count"] for row in board["top_questions"]}
    assert top["is there a hostel"] >= 2
    assert sum(board["by_hour"]) == board["totals"]["questions"] and len(board["daily"]) == 30
    assert board["totals"]["avg_seconds"] is not None and board["timezone"] == "Asia/Kolkata"
    assert any(row["question"] == "zzqx wvvy plorp" and not row["answered"] for row in board["unanswered"])


def test_questions_are_listed_by_how_often_or_newest_first(tmp_path):
    from rag.dashboard import build_dashboard
    from rag.feedback import FeedbackLog

    settings = make_settings(tmp_path / "data")
    log = FeedbackLog(settings.data_dir / "feedback")
    for question in ("Is there a pool?", "Bus to Madurai?", "bus to madurai", "Is there a gym?", "IS THERE A POOL", "is there a pool", "Any clubs?"):
        log.asked(question, "no_answer", 1.0)
        log.unanswered(question)
    AnswerStore(settings.data_dir / "admin").save("Any clubs?", "Yes, ten clubs.")
    board = build_dashboard(settings, log)
    assert [r["question"] for r in board["top_questions"]] == ["Is there a pool?", "Bus to Madurai?", "Is there a gym?", "Any clubs?"]
    assert [r["question"] for r in board["newest_questions"]] == ["Any clubs?", "Is there a pool?", "Is there a gym?", "Bus to Madurai?"]
    # the unanswered list: the same orders, with the answered question at the end
    assert [r["question"] for r in board["unanswered"]] == ["Is there a pool?", "Bus to Madurai?", "Is there a gym?", "Any clubs?"]
    assert [r["question"] for r in board["unanswered_newest"]] == ["Is there a pool?", "Is there a gym?", "Bus to Madurai?", "Any clubs?"]
    assert board["unanswered_newest"][-1]["answered"] and board["totals"]["unanswered_open"] == 3


def test_admin_answers_are_chunked_like_pages(settings):
    store = AnswerStore(settings.data_dir / "admin")
    entry = store.save("Is there a canteen?", "Yes. The canteen is open 8 AM to 6 PM.\n\nIt serves lunch.",
                       resolves=["is there a canteen on campus"])
    chunks = answer_chunks(settings)
    assert len(chunks) == 1 and chunks[0].doc_id == "admin-" + entry["id"]
    assert chunks[0].url == f"/api/answers/{entry['id']}" and "8 AM to 6 PM" in chunks[0].text
    assert "Is there a canteen?" in chunks[0].embedding_text()
    assert store.resolved_keys() == {"is there a canteen", "is there a canteen on campus"}
    assert merge_answer_chunks(settings) == 1 and merge_answer_chunks(settings) == 1  # replaced, never doubled


def test_an_admin_answer_is_found_by_the_next_visitor(pipeline, tmp_path):
    from rag.api.services import Services
    from rag.embeddings.base import HashingEmbedder

    # a copy of the demo knowledge base, so the shared one stays as it is
    settings = make_settings(tmp_path / "data", admin_token="admin-secret")
    shutil.copytree(pipeline.settings.processed_dir, settings.processed_dir)
    services = Services(settings, embedder=HashingEmbedder(settings.hashing_dim), load_llm=False)
    try:
        with TestClient(create_app(settings, services=services)) as client:
            question = "Does the college run a summer coding camp for school students?"
            before = client.post("/api/chat", json={"message": question}).json()
            saved = client.post("/api/admin/answers", headers=ADMIN, json={
                "question": question, "resolves": [question],
                "answer": "Yes. The summer coding camp for school students runs every May for two weeks."}).json()
            answer_id, job = saved["answer"]["id"], saved["indexing"]
            for _ in range(100):
                if client.get(f"/api/admin/jobs/{job}", headers=ADMIN).json()["state"] in ("finished", "failed"):
                    break
                time.sleep(0.1)
            assert client.get(f"/api/admin/jobs/{job}", headers=ADMIN).json()["state"] == "finished"
            after = client.post("/api/chat", json={"message": "summer coding camp for school students"}).json()
            assert f"/api/answers/{answer_id}" in [s["url"] for s in after["sources"]]
            assert "every May" in after["answer"] and before["mode"] != after["mode"] or "every May" in after["answer"]
            page = client.get(f"/api/answers/{answer_id}")
            assert page.status_code == 200 and "every May" in page.text and "admission office" in page.text
            board = client.get("/api/admin/dashboard", headers=ADMIN).json()
            assert all(row["answered"] for row in board["unanswered"] if row["key"] == question.lower().rstrip("?"))
            # deleting it takes it out of the index again
            client.delete(f"/api/admin/answers/{answer_id}", headers=ADMIN)
            assert client.get(f"/api/answers/{answer_id}").status_code == 404
    finally:
        services.close()
