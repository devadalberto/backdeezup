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


@pytest.fixture
def mac_photos(media_root):
    """Three small Mac pictures in the hidden collection and one normal photo, as {title: id}."""
    from django.core.files.base import ContentFile
    from wagtail.models import Collection

    hidden = Collection.get_first_root_node().add_child(name="Mac Photos thumbnails")
    return {name: VaultImage.objects.create(title=name, file=ContentFile(_jpeg("red"), f"{name}.jpg"), **extra).pk
            for name, extra in (("copy", {"collection": hidden}), ("only", {"collection": hidden}),
                                ("face", {"collection": hidden}), ("normal", {}))}


def test_gallery_hides_mac_thumbnails_until_asked(staff, mac_photos):
    page = staff.get("/vault/gallery/")
    assert page.context["total"] == 1 and page.context["hidden"] == 3
    hidden = VaultImage.objects.get(pk=mac_photos["only"]).collection_id
    assert staff.get(f"/vault/gallery/?collection={hidden}").context["total"] == 3
    assert VaultImage.objects.count() == 4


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


def test_the_list_can_come_from_standard_input(staff, mac_photos, monkeypatch):
    monkeypatch.setattr("sys.stdin", io.StringIO(f"{mac_photos['only']}\n"))
    call_command("show_hidden_photos", "-", stdout=io.StringIO())
    assert _gallery_titles(staff) == {"normal", "only"}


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


def _iphone_picture(taken_sideways=False):
    """HEIC bytes: 60x40, red on the left and blue on the right, with a color profile."""
    import pillow_heif
    from PIL import ImageCms

    img = Image.new("RGB", (60, 40), "red")
    img.paste("blue", (30, 0, 60, 40))
    exif = Image.Exif()
    if taken_sideways:
        exif[0x0112] = 6  # to be turned a quarter clockwise
    buf = io.BytesIO()
    pillow_heif.from_pillow(img).save(
        buf, quality=90, exif=exif.tobytes(),
        icc_profile=ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes())
    return buf.getvalue()


def _tile_link(staff):
    import re
    from html import unescape

    return unescape(re.search(r'class="tile" href="([^"]+)"', staff.get("/photos/").content.decode()).group(1))


@pytest.mark.parametrize("name", ["IMG_1.HEIC", "IMG_1.heif"])
def test_heic_opens_full_size_as_a_jpeg(media_root, staff, name):
    original = _asset(media_root, "h", name, _iphone_picture(), "image/heic", os.path.splitext(name)[1])
    before = open(original, "rb").read()
    _run()
    r = staff.get(_tile_link(staff))
    assert r.status_code == 200 and r["Content-Type"] == "image/jpeg"
    shown = Image.open(io.BytesIO(r.content))
    assert shown.format == "JPEG" and shown.size == (60, 40)
    assert shown.info.get("icc_profile")
    assert open(original, "rb").read() == before
    assert open(VaultImage.objects.get().file.path, "rb").read() == before


def test_a_picture_taken_sideways_is_shown_upright(media_root, staff):
    _asset(media_root, "h", "IMG_2.HEIC", _iphone_picture(taken_sideways=True), "image/heic", ".HEIC")
    _run()
    shown = Image.open(io.BytesIO(staff.get(_tile_link(staff)).content)).convert("RGB")
    assert shown.size == (40, 60)
    top, bottom = shown.getpixel((20, 5)), shown.getpixel((20, 55))
    assert top[0] > 200 > 60 > top[2] and bottom[2] > 200 > 60 > bottom[0]


def test_pictures_browsers_can_show_open_as_they_are(media_root, staff):
    _asset(media_root, "j", "beach.JPG", _jpeg("red"), "image/jpeg", ".JPG")
    _run()
    assert _tile_link(staff) == VaultImage.objects.get().file.url


def test_the_review_page_gets_a_heic_it_can_show(media_root, staff):
    _asset(media_root, "h", "IMG_1.HEIC", _iphone_picture(), "image/heic", ".HEIC")
    _run()
    url = staff.get("/api/vault/next-undecided").json()["url"]
    assert staff.get(url)["Content-Type"] == "image/jpeg"


def test_full_size_pictures_need_sign_in_and_are_not_saved(media_root, staff, client):
    _asset(media_root, "h", "IMG_1.HEIC", _iphone_picture(), "image/heic", ".HEIC")
    _run()
    link = _tile_link(staff)
    files = sorted(os.walk(media_root))
    assert "private" in staff.get(link)["Cache-Control"]
    assert sorted(os.walk(media_root)) == files
    client.logout()
    assert client.get(link).status_code == 302


@pytest.mark.parametrize("problem", ["damaged", "missing", "unknown"])
def test_a_picture_that_cannot_be_read_is_not_found(media_root, staff, problem):
    from django.core.files.base import ContentFile

    data = _iphone_picture()
    image = VaultImage.objects.create(title="x", file=ContentFile(data, "x.heic"), width=60, height=40)
    if problem == "damaged":
        with open(image.file.path, "wb") as f:
            f.write(data[:200])
    elif problem == "missing":
        os.remove(image.file.path)
    pk = 999999 if problem == "unknown" else image.pk
    assert staff.get(f"/photos/{pk}/view/").status_code == 404
