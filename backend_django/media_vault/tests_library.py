"""Import keeps originals; gallery, streaming, documents and vault pages render."""
import io
import os
import tempfile
from datetime import timezone as dt_timezone

import pytest
from django.contrib.auth import get_user_model
from django.core.management import call_command
from PIL import Image

from google_media_backup.models import DriveAsset
from media_vault.dates import taken_at_from_file
from media_vault.models import VaultDocument, VaultImage, VaultMedia

pytestmark = pytest.mark.django_db


@pytest.fixture
def media_root(settings):
    with tempfile.TemporaryDirectory() as root:
        settings.MEDIA_ROOT = root
        os.makedirs(os.path.join(root, "drive"))
        yield root


@pytest.fixture
def staff(client):
    client.force_login(get_user_model().objects.create_user("lib", password="x", is_staff=True))
    return client


def _jpeg(color, taken=None):
    img, buf = Image.new("RGB", (40, 40), color), io.BytesIO()
    exif = Image.Exif()
    if taken:
        exif.get_ifd(0x8769)[0x9003] = taken
    img.save(buf, "JPEG", exif=exif)
    return buf.getvalue()


def _asset(root, drive_id, name, data, mime, ext, md5=""):
    path = os.path.join(root, "drive", drive_id.replace(":", "_") + ext)
    with open(path, "wb") as f:
        f.write(data)
    DriveAsset.objects.create(drive_id=drive_id, name=name, mime_type=mime, state="VERIFIED",
                              download_path=path, md5_checksum=md5)
    return path


def _run(**kw):
    call_command("import_media", source="drive", stdout=io.StringIO(), **kw)


def test_import_keeps_originals_and_is_repeatable(media_root):
    originals = {
        _asset(media_root, "a", "beach.jpg", _jpeg("red", "2015:06:01 10:00:00"), "image/jpeg", ".jpg"): "a",
        _asset(media_root, "takeout:b", "walk.jpg", _jpeg("blue"), "image/jpeg", ".jpg"): "takeout:b",
        _asset(media_root, "c", "report.pdf", b"%PDF-1.4 x", "application/pdf", ".pdf"): "c",
        _asset(media_root, "d", "font.otf", b"OTTO data", "application/x-font-otf", ".bin"): "d",
    }
    before = {p: open(p, "rb").read() for p in originals}
    _run()
    _run()
    assert (VaultImage.objects.count(), VaultDocument.objects.count()) == (2, 2)
    for path, drive_id in originals.items():
        assert open(path, "rb").read() == before[path]
        assert DriveAsset.objects.get(drive_id=drive_id).download_path == path
    assert VaultImage.objects.get(source_id="a").taken_at.year == 2015
    assert VaultImage.objects.get(source_id="takeout:b").source_type == "photos"
    assert VaultDocument.objects.get(source_id="d").filename.endswith(".otf")
    # Deleting from the vault leaves the backup alone
    VaultImage.objects.get(source_id="a").delete()
    assert all(os.path.exists(p) for p in originals)


def test_same_content_is_imported_once(media_root):
    data = _jpeg("green")
    _asset(media_root, "x", "x.jpg", data, "image/jpeg", ".jpg", md5="m1")
    _asset(media_root, "photos:x", "x.jpg", data, "image/jpeg", ".jpg", md5="m1")
    _asset(media_root, "y", "y.jpg", data, "image/jpeg", ".jpg")
    _run()
    assert VaultImage.objects.count() == 1


def test_limit_and_dry_run(media_root):
    for i, color in enumerate(("red", "blue", "green")):
        _asset(media_root, f"n{i}", f"{i}.jpg", _jpeg(color), "image/jpeg", ".jpg")
    _run(dry_run=True)
    assert VaultImage.objects.count() == 0
    _run(limit=2)
    assert VaultImage.objects.count() == 2


def test_video_date(tmp_path):
    seconds = 3_500_000_000  # since 1904
    mvhd = b"mvhd" + bytes(4) + seconds.to_bytes(4, "big") + bytes(12)
    mvhd = (len(mvhd) + 4).to_bytes(4, "big") + mvhd
    moov = (len(mvhd) + 8).to_bytes(4, "big") + b"moov" + mvhd
    path = tmp_path / "v.mov"
    path.write_bytes((16).to_bytes(4, "big") + b"ftypqt  " + bytes(4) + moov)
    assert taken_at_from_file(str(path)).astimezone(dt_timezone.utc).year == 2014
    path.write_bytes(b"not a video")
    assert taken_at_from_file(str(path)) is None


def test_gallery(media_root, staff, client):
    _asset(media_root, "g1", "beach.jpg", _jpeg("red", "2015:06:01 10:00:00"), "image/jpeg", ".jpg")
    _asset(media_root, "g2", "plain.jpg", _jpeg("blue"), "image/jpeg", ".jpg")
    _run()
    body = staff.get("/vault/gallery/").content.decode()
    assert body.index("beach.jpg") < body.index("plain.jpg")
    assert "Jun 1, 2015" in body and "fill-300x300" in body
    assert "plain.jpg" not in staff.get("/vault/gallery/?year=2015").content.decode()
    assert "beach.jpg" not in staff.get("/vault/gallery/?year=none").content.decode()
    client.logout()
    assert client.get("/vault/gallery/").status_code == 302


def test_stream_suffix_and_bad_range(media_root, staff):
    path = _asset(media_root, "v", "clip.mp4", bytes(range(100)), "video/mp4", ".mp4")
    _run()
    url = f"/vault/stream/{VaultMedia.objects.get().pk}/"
    tail = staff.get(url, HTTP_RANGE="bytes=-10")
    assert tail.status_code == 206 and b"".join(tail.streaming_content) == open(path, "rb").read()[-10:]
    assert staff.get(url, HTTP_RANGE="bytes=500-").status_code == 416


def test_document_link(media_root, staff):
    _asset(media_root, "doc", "Tax report", b"%PDF-1.4 y", "application/pdf", ".bin")
    _run()
    doc = VaultDocument.objects.get()
    r = staff.get(f"/documents/{doc.pk}/", follow=True)
    assert r.status_code == 200 and doc.filename == "Tax_report.pdf"
    assert staff.get("/documents/999999/").status_code == 404


def test_vault_pages_render(client):
    from wagtail.models import Page, Site

    from media_vault.pages import MediaGalleryPage, VaultHomePage

    home = Page.objects.get(depth=1).add_child(instance=VaultHomePage(title="Vault", slug="vault-x"))
    home.add_child(instance=MediaGalleryPage(title="Trips", slug="trips"))
    Site.objects.all().delete()
    Site.objects.create(hostname="testserver", root_page=home, is_default_site=True)
    r = client.get("/vault/")
    assert r.status_code == 200 and "/vault/gallery/" in r.content.decode() and "Trips" in r.content.decode()
    assert client.get("/vault/trips/").status_code == 200


def test_cms_lists_search_and_vault_ops(media_root, client):
    client.force_login(get_user_model().objects.create_superuser("boss", password="x"))
    _asset(media_root, "s1", "sunset.jpg", _jpeg("red"), "image/jpeg", ".jpg")
    _asset(media_root, "s2", "clip.mp4", b"video", "video/mp4", ".mp4")
    _run()
    for model in ("vaultimage", "vaultmedia", "vaultdocument"):
        assert client.get(f"/cms/snippets/media_vault/{model}/?q=sun").status_code == 200
    assert "clip.mp4" in client.get("/cms/media/").content.decode()
    assert client.get("/admin/vault/ops/").status_code == 200


def test_gallery_hides_mac_thumbnails_until_asked(media_root, staff):
    from django.core.files.base import ContentFile
    from wagtail.models import Collection

    hidden = Collection.get_first_root_node().add_child(name="Mac Photos thumbnails")
    for name, extra in (("shown", {}), ("tiny", {"collection": hidden})):
        VaultImage.objects.create(title=name, file=ContentFile(_jpeg("red"), f"{name}.jpg"), **extra)
    page = staff.get("/vault/gallery/")
    assert page.context["total"] == 1 and page.context["hidden"] == 1
    assert staff.get(f"/vault/gallery/?collection={hidden.pk}").context["total"] == 1
    assert VaultImage.objects.count() == 2


@pytest.fixture
def mac_photos(media_root):
    """Three small Mac pictures in the hidden collection and one normal photo, as {title: id}."""
    from django.core.files.base import ContentFile
    from wagtail.models import Collection

    hidden = Collection.get_first_root_node().add_child(name="Mac Photos thumbnails")
    return {name: VaultImage.objects.create(title=name, file=ContentFile(_jpeg("red"), f"{name}.jpg"), **extra).pk
            for name, extra in (("copy", {"collection": hidden}), ("only", {"collection": hidden}),
                                ("face", {"collection": hidden}), ("normal", {}))}


def _show(tmp_path, *ids, **options):
    listed = tmp_path / "ids.txt"
    listed.write_text("".join(f"{i}\n" for i in ids))
    out = io.StringIO()
    call_command("show_hidden_photos", str(listed), stdout=out, **options)
    return out.getvalue()


def _gallery_titles(staff, query=""):
    return {item["obj"].title for item in staff.get(f"/vault/gallery/{query}").context["items"]}


def test_listed_hidden_photos_join_the_normal_photos(staff, mac_photos, tmp_path):
    from wagtail.models import Collection

    for _ in range(2):  # running it again changes nothing
        _show(tmp_path, mac_photos["only"], mac_photos["face"])
        assert _gallery_titles(staff) == {"normal", "only", "face"}
    shown = Collection.objects.get(name="Mac Photos, only copy")
    assert _gallery_titles(staff, f"?collection={shown.pk}") == {"only", "face"}
    assert staff.get("/vault/gallery/").context["hidden"] == 1
    assert VaultImage.objects.count() == 4


def test_shown_photos_can_be_hidden_again(staff, mac_photos, tmp_path):
    _show(tmp_path, mac_photos["only"], mac_photos["face"])
    _show(tmp_path, mac_photos["face"], hide=True)
    assert _gallery_titles(staff) == {"normal", "only"}


def test_a_dry_run_shows_nothing_yet(staff, mac_photos, tmp_path):
    assert "1" in _show(tmp_path, mac_photos["only"], dry_run=True)
    assert _gallery_titles(staff) == {"normal"}


@pytest.mark.parametrize("wrong", ["normal", "missing", "text", "nothing"])
def test_a_wrong_list_changes_nothing(staff, mac_photos, tmp_path, wrong):
    from django.core.management.base import CommandError

    ids = {"normal": [mac_photos["only"], mac_photos["normal"]], "missing": [mac_photos["only"], 999999],
           "text": [mac_photos["only"], "only.jpg"], "nothing": []}[wrong]
    with pytest.raises(CommandError):
        _show(tmp_path, *ids)
    assert _gallery_titles(staff) == {"normal"}


def test_the_page_says_what_is_hidden_and_that_nothing_was_deleted(staff, mac_photos, tmp_path):
    _show(tmp_path, mac_photos["only"], mac_photos["face"])
    body = " ".join(staff.get("/vault/gallery/").content.decode().split())
    assert "1 small copy made by the Mac Photos app is hidden" in body
    assert "already in your library" in body and "Nothing was deleted" in body
    _show(tmp_path, mac_photos["face"], hide=True)
    assert "2 small copies made by the Mac Photos app are hidden" in staff.get("/vault/gallery/").content.decode()
