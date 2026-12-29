import asyncio
from datetime import datetime, timedelta, timezone
from unittest import mock

from rag.refresh import RefreshResult, _refresh_in_server, last_refresh, next_refresh, run_refresh

TZ = timezone(timedelta(hours=5, minutes=30))
REPORT = {"documents": 120, "images": 40, "chunks": 900,
          "index": {"text": {"changed_documents": 3, "removed_documents": 1, "upserted": 25, "deleted": 9},
                    "images": {"upserted": 2}}}


def schedule(every=30, hour=2):
    return mock.Mock(refresh_every_days=every, refresh_hour=hour)


def test_next_refresh_is_at_night_after_the_interval():
    now = datetime(2026, 11, 19, 15, 0, tzinfo=TZ)
    last = datetime(2026, 11, 1, 2, 40, tzinfo=TZ)
    assert next_refresh(schedule(), last, now) == datetime(2026, 12, 2, 2, 0, tzinfo=TZ)  # 1 Dec 02:40 has passed 02:00


def test_never_refreshed_or_overdue_runs_the_coming_night():
    now = datetime(2026, 11, 19, 15, 0, tzinfo=TZ)
    tonight = datetime(2026, 11, 20, 2, 0, tzinfo=TZ)
    assert next_refresh(schedule(), None, now) == tonight
    assert next_refresh(schedule(), now - timedelta(days=90), now) == tonight  # the server was off: catch up
    early = datetime(2026, 11, 19, 1, 0, tzinfo=TZ)
    assert next_refresh(schedule(), None, early) == datetime(2026, 11, 19, 2, 0, tzinfo=TZ)


def test_a_refresh_is_recorded_and_the_admin_is_told_what_changed(settings):
    pipeline = mock.Mock(return_value=REPORT)
    with mock.patch("rag.refresh.notify") as notify:
        result = run_refresh(settings, run=pipeline)
    stages = pipeline.call_args.args[1]
    assert stages == ("crawl", "extract", "images", "chunk", "index") and pipeline.call_args.kwargs == {"full": False}
    assert result.ok and notify.call_args.args[1] is result
    assert "3 pages changed" in result.subject()
    text = result.text()
    assert "Pages read:            120" in text and "Pages removed:         1" in text
    assert last_refresh(settings) is not None


def test_a_failed_refresh_says_so_and_keeps_the_old_answers(settings):
    with mock.patch("rag.refresh.notify"):
        result = run_refresh(settings, run=mock.Mock(side_effect=RuntimeError("Crawl failed or returned no pages")))
    assert not result.ok and "FAILED" in result.subject()
    assert "Crawl failed" in result.text() and "previous version of the website" in result.text()
    assert last_refresh(settings) is not None  # a failure waits for the next month too, instead of retrying all night


def test_no_email_set_up_means_no_email(settings):
    from rag.refresh import notify

    started = datetime.now(TZ)
    with mock.patch("rag.feedback.send_email") as send:
        assert notify(settings, RefreshResult(True, started, started, report=REPORT)) is False
    send.assert_not_called()


def test_the_running_server_refreshes_through_its_reindex_job(settings):
    job = mock.Mock(state="finished", report=REPORT, error="")
    services = mock.Mock()
    services.start_reindex.return_value = job
    with mock.patch("rag.refresh.notify") as notify:
        result = asyncio.run(_refresh_in_server(settings, services))
    services.start_reindex.assert_called_once_with(full=False, recrawl=True)
    assert result.ok and result.report == REPORT and notify.called


def test_refresh_command_shows_when_it_runs(settings, capsys, monkeypatch):
    from rag import cli

    monkeypatch.setattr(cli, "get_settings", lambda: settings)
    assert cli.main(["refresh", "--when"]) == 0
    assert '"last_refresh": null' in capsys.readouterr().out


def test_the_server_runs_the_monthly_refresh_only_when_switched_on(pipeline, services):
    from fastapi.testclient import TestClient

    from rag.api.app import create_app

    started = []

    async def fake_refreshes(settings, running_services):
        started.append((settings.refresh_every_days, running_services))
        await asyncio.Event().wait()  # sleeps until the server stops

    with mock.patch("rag.api.app.scheduled_refreshes", fake_refreshes):
        for every in (0, 30):
            app = create_app(pipeline.settings.model_copy(update={"refresh_every_days": every}), services=services)
            with TestClient(app) as client:
                assert client.get("/api/health").status_code == 200
    assert started == [(30, services)]


def test_a_crawl_far_smaller_than_last_time_keeps_the_old_knowledge_base(tmp_path, monkeypatch):
    """15 Dec: a refresh limited to 400 pages deleted most of the knowledge base. Now it is kept."""
    import pytest

    from rag import pipeline
    from rag.extraction import stage as extraction
    from tests.conftest import make_settings

    settings = make_settings(tmp_path / "data")
    settings.ensure_dirs()
    settings.pages_file.write_text("".join(f'{{"n": {i}}}\n' for i in range(100)), encoding="utf-8")
    settings.documents_file.write_text("".join(f'{{"n": {i}}}\n' for i in range(90)), encoding="utf-8")
    settings.chunks_file.write_text('{"old": true}\n' * 300, encoding="utf-8")
    pages_before, chunks_before = settings.pages_file.read_bytes(), settings.chunks_file.read_bytes()

    def small_crawl(s, urls_file=None):
        s.pages_file.write_text('{"n": 1}\n' * 40, encoding="utf-8")

    monkeypatch.setattr(pipeline, "run_crawl_subprocess", small_crawl)
    extracted = mock.Mock(return_value=[])
    monkeypatch.setattr(extraction, "run_extraction", extracted)
    with pytest.raises(pipeline.RefreshTooSmall, match="only 40 pages.*100 last time.*CRAWL_MAX_PAGES"):
        pipeline.run_pipeline(settings, ("crawl", "extract", "images", "chunk", "index"))
    assert settings.pages_file.read_bytes() == pages_before and settings.chunks_file.read_bytes() == chunks_before
    assert not extracted.called  # nothing after the crawl ran

    def full_crawl(s, urls_file=None):
        s.pages_file.write_text('{"n": 1}\n' * 95, encoding="utf-8")

    def extract_fewer(s):  # the pages are there but most could not be read
        s.documents_file.write_text('{"n": 1}\n' * 20, encoding="utf-8")
        return [None] * 20

    monkeypatch.setattr(pipeline, "run_crawl_subprocess", full_crawl)
    monkeypatch.setattr(extraction, "run_extraction", extract_fewer)
    with pytest.raises(pipeline.RefreshTooSmall, match="only 20 documents"):
        pipeline.run_pipeline(settings, ("crawl", "extract"))
    assert settings.pages_file.read_bytes() == pages_before
    assert settings.documents_file.read_text(encoding="utf-8").count("\n") == 90

    def extract_all(s):
        s.documents_file.write_text('{"n": 1}\n' * 88, encoding="utf-8")
        return [None] * 88

    monkeypatch.setattr(extraction, "run_extraction", extract_all)
    assert pipeline.run_pipeline(settings, ("crawl", "extract")) == {"documents": 88}  # a normal month
    assert not (settings.data_dir / "before_refresh").exists()


def test_the_email_warns_when_a_limit_left_something_out():
    now = datetime.now(TZ)

    def text(**limits) -> str:
        return RefreshResult(True, now, now, report={**REPORT, "limits": limits}).text()

    assert "Warning" not in text() and "Warning" not in RefreshResult(True, now, now, report=REPORT).text()
    pages = text(pages={"used": 400})
    assert "Warning: the crawl stopped at its limit of 400 pages" in pages and "CRAWL_MAX_PAGES" in pages and "IMAGE_MAX" not in pages
    # the image limit is a choice (the main pages' images), so it is said, not warned about
    images = text(images={"used": 1500, "on_website": 5908})
    assert "Warning" not in images and "of 5908 on the website" in images and "on the website" not in text()


def test_the_pipeline_reports_the_limits_it_reached(tmp_path, monkeypatch):
    from rag import pipeline
    from rag.images import stage as images
    from rag.utils import update_status
    from tests.conftest import make_settings

    settings = make_settings(tmp_path / "data", crawl_max_pages=400, image_max_count=1500)

    def run(limit_reached: bool, on_website: int) -> dict:
        monkeypatch.setattr(pipeline, "run_crawl_subprocess", lambda s: update_status(s.status_file, "crawl", limit_reached=limit_reached))
        monkeypatch.setattr(images, "run_image_stage", lambda s: update_status(s.status_file, "images", on_website=on_website) or [])
        return pipeline.run_pipeline(settings, ("crawl", "images")).get("limits", {})

    assert run(False, 1500) == {}
    assert run(True, 5908) == {"pages": {"used": 400}, "images": {"used": 1500, "on_website": 5908}}


def run_until_waiting(settings, services=None):
    """The server's schedule, from its start until it waits for the next refresh; returns when that is."""
    from rag import refresh

    planned = []

    async def stop(seconds):
        raise asyncio.CancelledError

    original = refresh.next_refresh

    def spy(s, last, now=None):
        planned.append(original(s, last, now))
        return planned[-1]

    with mock.patch("rag.refresh.notify") as notify, mock.patch("rag.refresh.next_refresh", spy), mock.patch("rag.refresh.asyncio.sleep", stop):
        try:
            asyncio.run(refresh.scheduled_refreshes(settings, services))
        except asyncio.CancelledError:
            pass
    return planned[0], notify


def test_a_refresh_cut_off_by_a_stopped_server_is_told_once_and_not_repeated_every_night(settings):
    """27 Dec: the server ran out of memory at the refresh's last step; no email, and the same again the next night."""
    settings.refresh_every_days = 30
    job = mock.Mock(state="running")
    services = mock.Mock()
    services.start_reindex.return_value = job

    async def killed(seconds):
        raise SystemExit  # the process is gone while the job runs

    with mock.patch("rag.refresh.asyncio.sleep", killed), mock.patch("rag.refresh.notify"):
        try:
            asyncio.run(_refresh_in_server(settings, services))
        except SystemExit:
            pass
    assert last_refresh(settings) is None  # nothing was finished

    at, notify = run_until_waiting(settings)  # the server starts again
    result = notify.call_args.args[1]
    assert not result.ok and "FAILED" in result.subject() and "server stopped during the update" in result.text()
    assert (at - datetime.now(TZ)).days >= 28
    assert run_until_waiting(settings)[1].called is False  # told once


def test_a_finished_refresh_is_not_reported_as_cut_off(settings):
    settings.refresh_every_days = 30
    for state, error in (("finished", ""), ("failed", "no network")):
        services = mock.Mock()
        services.start_reindex.return_value = mock.Mock(state=state, report=REPORT, error=error)
        with mock.patch("rag.refresh.notify"):
            asyncio.run(_refresh_in_server(settings, services))
        assert run_until_waiting(settings)[1].called is False


def test_a_refresh_that_could_not_start_changes_nothing(settings):
    services = mock.Mock()
    services.start_reindex.side_effect = RuntimeError("A reindex job is already running")
    try:
        asyncio.run(_refresh_in_server(settings, services))
    except RuntimeError:
        pass
    settings.refresh_every_days = 30
    assert run_until_waiting(settings)[1].called is False


def test_the_last_finished_refresh_is_known_while_one_runs(settings):
    from rag.refresh import mark_started, save_result

    now = datetime.now(TZ).replace(microsecond=0)
    save_result(settings, RefreshResult(True, now, now, report=REPORT))
    mark_started(settings, now)
    assert last_refresh(settings) == now
