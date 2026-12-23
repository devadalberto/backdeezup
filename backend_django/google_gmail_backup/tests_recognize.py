"""Finding mail by the text in scanned attachments. The scans are made up and drawn here.

Needs pdftoppm and tesseract with English, Spanish and Portuguese, like the Dockerfile installs.
"""
import io
import json
import os
import shutil
import zipfile

import pytest
import reportlab
from django.core.management import CommandError, call_command
from django.db import connection
from PIL import Image, ImageDraw, ImageFilter, ImageFont

from google_gmail_backup import documents, recognize, search
from google_gmail_backup import scans as queue
from google_gmail_backup.models import GmailAttachmentText
from google_gmail_backup.reader import index_attachments
from google_gmail_backup.tasks import task_recognize_scans
from google_gmail_backup.tests_documents import _ids, _index, _sample, _with_files
from google_gmail_backup.tests_reader import _save, root, staff  # noqa: F401  (fixtures)

pytestmark = pytest.mark.skipif(
    not os.environ.get("CI") and not (shutil.which("tesseract") and shutil.which("pdftoppm")),
    reason="tesseract and pdftoppm are not installed")

FONT = os.path.join(os.path.dirname(reportlab.__file__), "fonts", "Vera.ttf")
LETTER = "The tenant pays a deposit\nfor the lighthouse cottage\nbefore the first of September."
CARTA = "El señor Muñoz paga la fianza\nde la cabaña del faro mañana\npor la próxima estación."
CARTA_PT = "O senhor João não pagou\na caução da casa do farol\nantes da próxima estação."


def _picture(text="", turn=0):
    """A slightly crooked, blurred and noisy A4 page."""
    page = Image.new("L", (1240, 1754), 250)
    ImageDraw.Draw(page).multiline_text((120, 200), text, font=ImageFont.truetype(FONT, 38), fill=40, spacing=24)
    page = page.rotate(0.7, fillcolor=248, resample=Image.Resampling.BICUBIC).filter(ImageFilter.GaussianBlur(0.8))
    return Image.blend(page, Image.effect_noise(page.size, 40), 0.15).rotate(turn, expand=True)


def _scan(*pages, turn=0):
    Image.init()
    out = io.BytesIO()
    first, *rest = [_picture(text, turn).convert("RGB") for text in pages]
    first.save(out, "PDF", resolution=150, save_all=True, append_images=rest)
    return out.getvalue()


def _word_file_with_a_scan():
    picture, out = io.BytesIO(), io.BytesIO()
    _picture(LETTER).save(picture, "PNG")
    with zipfile.ZipFile(out, "w") as z:
        z.writestr("word/document.xml", "<document/>")
        z.writestr("word/media/image1.png", picture.getvalue())
    return out.getvalue()


# ── Reading a scan ───────────────────────────────────────────────────────────

@pytest.mark.parametrize("text, words", [
    (LETTER, "lighthouse cottage"), (CARTA, "señor Muñoz"), (CARTA_PT, "caução")])
def test_the_text_of_a_scan_is_read_in_three_languages(text, words):
    assert words in recognize.read(_scan(text)).text


@pytest.mark.parametrize("turn", [90, 180])
def test_a_page_scanned_the_wrong_way_round_is_read(turn):
    assert "lighthouse" in recognize.read(_scan("\n".join([LETTER] * 5), turn=turn)).text


def test_all_pages_are_read_and_a_blank_one_adds_nothing():
    text = recognize.read(_scan(LETTER, "", CARTA)).text
    assert "lighthouse" in text and "cabaña" in text
    assert recognize.read(_scan("")).text == ""


def test_a_picture_in_a_word_file_is_read():
    assert "lighthouse" in recognize.read(_word_file_with_a_scan()).text
    assert recognize.read(_sample("letter.doc")).text == ""


@pytest.mark.parametrize("data", [b"%PDF-1.4 cut off", b"PK\x03\x04 nonsense"])
def test_a_damaged_file_says_so(data):
    with pytest.raises(documents.Unreadable, match="damaged"):
        recognize.read(data)


def test_a_very_large_picture_is_read():
    out, picture = io.BytesIO(), io.BytesIO()
    _picture(LETTER).resize((6000, 8488)).convert("RGB").save(picture, "JPEG")
    with zipfile.ZipFile(out, "w") as z:
        z.writestr("word/media/image1.jpeg", picture.getvalue())
    assert "lighthouse" in recognize.read(out.getvalue()).text


def test_a_word_file_cannot_make_it_open_other_files(tmp_path):
    _picture(LETTER).save(tmp_path / "private.png")
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr("word/media/image1.png", f"{tmp_path}/private.png\n" * 1000)
    with pytest.raises(documents.Unreadable, match="failed"):
        recognize.read(out.getvalue())


def test_a_slow_file_is_given_up(monkeypatch):
    scan = _scan(LETTER)
    with pytest.raises(documents.Unreadable, match="took too long"):
        recognize.read(scan, seconds=0)
    monkeypatch.setattr(recognize, "SECONDS_PER_STEP", 0.001)
    with pytest.raises(documents.Unreadable, match="took too long"):
        recognize.read(scan)


def test_a_program_that_fails_is_not_taken_for_an_empty_page(monkeypatch):
    monkeypatch.setattr(recognize, "_LIMITED", recognize._LIMITED.replace(str(recognize.MAX_MEMORY // 1024), "60000"))
    with pytest.raises(documents.Unreadable, match="damaged|failed"):
        recognize.read(_scan(LETTER))
    with pytest.raises(documents.Unreadable, match="text recognition failed"):
        recognize.read(_word_file_with_a_scan())


def test_the_programs_get_no_secrets_and_cannot_write_files(monkeypatch, tmp_path):
    monkeypatch.setenv("DJANGO_SECRET_KEY", "secret")
    assert b"secret" not in recognize._run(["env"], b"").stdout
    recognize._run(["dd", "if=/dev/zero", f"of={tmp_path}/f", "count=1"], b"")
    assert not (tmp_path / "f").exists() or (tmp_path / "f").stat().st_size == 0


# ── Finding mail by it ───────────────────────────────────────────────────────

def _recognize(**options):
    out = io.StringIO()
    call_command("recognize_mail_documents", stdout=out, **options)
    return out.getvalue()


@pytest.fixture
def scans(root):  # noqa: F811
    one = _save(root, _with_files(("scan.pdf", _scan(LETTER)), ("letter.pdf", _sample("letter.pdf"))), subject="Papers")
    two = _save(root, _with_files(("blank.pdf", _scan("")), ("carta.pdf", _scan(CARTA))), gid="b2", subject="Other")
    for m in (one, two):
        index_attachments(m)
        search.index_message(m)
    return one, two


@pytest.mark.django_db
def test_mail_is_found_by_its_scans(scans, staff):  # noqa: F811
    assert _ids("cabaña") == [] and _ids("tenant lighthouse") == ["a1"]
    assert "2 read, 1 without readable text, 0 still waiting" in _recognize()
    assert _ids("cabaña") == ["b2"] and _ids("attached") == ["a1", "b2"]
    assert "0 read, 0 without" in _recognize()  # nothing is done twice
    call_command("index_mail_text", workers=1, rebuild=True, stdout=io.StringIO())
    assert _ids("cabaña") == ["b2"]

    [m] = search.add_documents(search.find("september"), "september")
    assert [(d["name"], d["recognized"]) for d in m.found_in] == [("scan.pdf", True)]
    out = io.StringIO()
    call_command("mail", "search", "lighthouse", stdout=out)
    assert "scan.pdf (read from a scan): " in out.getvalue() and "letter.pdf: " in out.getvalue()
    out = io.StringIO()
    call_command("mail", "status", "--json", stdout=out)
    assert json.loads(out.getvalue())["documents"] == {
        "searchable": 3, "read from a scan": 2, "waiting": 0, "waiting for text recognition": 0,
        "no text, not even as a scan": 1}
    page = staff.get("/mail/?q=lighthouse").content.decode()
    assert "In scan.pdf (read from a scan): " in page and "In letter.pdf: " in page


@pytest.mark.django_db
def test_it_stops_when_time_is_up_and_continues_later(scans):
    assert "0 read, 0 without readable text, 3 still waiting" in _recognize(minutes=0.0000001)
    steps = queue.work()
    next(steps)
    steps.close()  # stopped halfway
    assert queue.waiting().count() == 2
    assert "0 still waiting" in _recognize()


@pytest.mark.django_db
def test_missing_programs_leave_every_scan_waiting(scans, monkeypatch):
    monkeypatch.setattr(recognize.shutil, "which", lambda name: None)
    with pytest.raises(CommandError, match="Not installed: pdftoppm, tesseract"):
        _recognize()
    monkeypatch.undo()
    monkeypatch.setattr(recognize, "LANGUAGES", ("eng", "xyz"))
    with pytest.raises(CommandError, match="language xyz"):
        _recognize()
    assert queue.waiting().count() == 3


@pytest.mark.django_db
def test_one_bad_scan_does_not_stop_the_others(scans, monkeypatch):
    real, calls = recognize.read, []
    monkeypatch.setattr(recognize, "read", lambda data: calls.append(1) or (1 / 0 if len(calls) == 1 else real(data)))
    assert "still waiting" in _recognize() and queue.waiting().count() == 0
    assert GmailAttachmentText.objects.filter(error="text recognition failed").count() == 1
    _index(retry=True)
    assert queue.waiting().count() == 2  # that one and the blank one can be tried again


@pytest.mark.django_db
def test_a_message_that_cannot_be_indexed_does_not_block_the_queue(scans, monkeypatch):
    real, calls = search.store, []
    monkeypatch.setattr(search, "store", lambda found: calls.append(1) or (1 / 0 if len(calls) == 1 else real(found)))
    assert "1 read, 2 without readable text, 0 still waiting" in _recognize()
    assert GmailAttachmentText.objects.filter(recognized=True).count() == 1


@pytest.mark.django_db
@pytest.mark.skipif("connection.vendor != 'postgresql'", reason="PostgreSQL lock")
def test_two_runs_at_once_do_not_do_the_same_work(scans):
    import psycopg2
    other = psycopg2.connect(**{k: v for k, v in connection.get_connection_params().items()
                                if k in ("dbname", "user", "password", "host", "port")})
    try:
        other.cursor().execute("SELECT pg_advisory_lock(%s)", [queue.LOCK])
        assert "3 still waiting" in _recognize()
    finally:
        other.close()
    assert "0 still waiting" in _recognize()


@pytest.mark.django_db
@pytest.mark.parametrize("problem", [recognize.Interrupted("killed"), OSError("disk"), MemoryError()])
def test_trouble_with_the_computer_leaves_scans_waiting(scans, monkeypatch, problem):
    def read(data):
        raise problem
    monkeypatch.setattr(recognize, "read", read)
    assert "0 read, 0 without readable text, 3 still waiting" in _recognize()


def test_a_killed_program_is_told_apart_from_a_bad_file():
    with pytest.raises(recognize.Interrupted):
        recognize._run(["sh", "-c", "kill -9 $$"], b"")


@pytest.mark.django_db
def test_a_scan_read_partly_is_kept_and_can_be_tried_again(scans, monkeypatch):
    real, calls = recognize._words, []
    with monkeypatch.context() as m:
        m.setattr(recognize, "_words", lambda picture: calls.append(1) or (None if len(calls) == 1 else real(picture)))
        m.setattr(recognize, "_pdf_page", lambda data, n, draw=recognize._pdf_page: draw(data, 0) if n < 2 else None)
        _recognize()
    assert GmailAttachmentText.objects.get(error="partly read from a scan").recognized
    _index(retry=True)
    assert queue.waiting().count() == 2
    _recognize()
    assert not GmailAttachmentText.objects.filter(error="partly read from a scan").exists()


@pytest.mark.django_db
def test_clearing_rows_during_a_run_does_not_break_it(scans):
    steps = queue.work()
    next(steps)
    queue.waiting().delete()
    assert list(steps) == []


@pytest.mark.django_db
def test_the_scheduled_job_starts_the_command_and_does_not_wait_for_it(scans, monkeypatch):
    started = []
    monkeypatch.setattr("subprocess.Popen", lambda command, **options: started.append(command))
    monkeypatch.setattr(recognize, "check", lambda: None)
    assert task_recognize_scans() == {"started": True, "waiting": 3}
    assert started[0][-2:] == ["recognize_mail_documents", "--minutes=20"] and queue.waiting().count() == 3
    queue.waiting().delete()
    assert task_recognize_scans()["skipped"] and len(started) == 1


@pytest.mark.django_db
def test_the_scheduled_job_can_be_turned_off(scans, settings):
    settings.RECOGNIZE_SCANS = False
    assert task_recognize_scans()["skipped"] and queue.waiting().count() == 3
