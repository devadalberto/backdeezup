import io
import logging
import mimetypes
import os
import re

from django.contrib.admin.views.decorators import staff_member_required
from django.core.paginator import Paginator
from django.db.models import Q
from django.http import FileResponse, Http404, HttpResponse, StreamingHttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.cache import patch_cache_control

logger = logging.getLogger(__name__)

GALLERY_PAGE_SIZE = 60
GALLERY_THUMB = "fill-300x300"
# Left out of the gallery unless picked in its collection filter.
MAC_THUMBNAILS = "Mac Photos thumbnails"
GALLERY_HIDDEN_COLLECTIONS = [MAC_THUMBNAILS]
STREAM_CHUNK = 256 * 1024
FULL_SIZE_JPEG = "original|format-jpeg|jpegquality-90"


def _photo_rows(kind="", source="", q="", collection=""):
    """([(taken timestamp, pk, "image" or "video", taken)] newest first with undated last, how many are hidden)."""
    from .models import VaultImage, VaultMedia

    rows, hidden = [], 0
    for name, model in (("image", VaultImage), ("video", VaultMedia)):
        qs = model.objects.all()
        if source:
            qs = qs.filter(source_type=source)
        if q:
            qs = qs.filter(title__icontains=q)
        if collection.isdigit():
            qs = qs.filter(collection_id=int(collection))
        if kind in ("image", "video") and kind != name:
            continue
        if not collection.isdigit():
            unwanted = Q(collection__name__in=GALLERY_HIDDEN_COLLECTIONS)
            hidden += qs.filter(unwanted).count()
            qs = qs.exclude(unwanted)
        rows += [(taken.timestamp() if taken else float("-inf"), pk, name, taken)
                 for pk, taken in qs.values_list("pk", "taken_at")]
    rows.sort(key=lambda row: row[:3], reverse=True)
    return rows, hidden


def _photo_items(rows):
    from .models import VaultImage, VaultMedia

    images = VaultImage.objects.prefetch_renditions(GALLERY_THUMB).in_bulk([r[1] for r in rows if r[2] == "image"])
    videos = VaultMedia.objects.in_bulk([r[1] for r in rows if r[2] == "video"])
    items = []
    for _, pk, name, taken in rows:
        obj = (images if name == "image" else videos).get(pk)
        if obj is None:
            continue
        thumb = ""
        if name == "image":
            try:
                thumb = obj.get_rendition(GALLERY_THUMB).url
            except Exception:  # one unreadable picture must not take the page down
                thumb = ""
        items.append({"obj": obj, "kind": name, "thumb": thumb,
                      "month": timezone.localtime(taken).strftime("%B %Y") if taken else "No date"})
    return items


def newest_photos(limit):
    return _photo_items(_photo_rows()[0][:limit])


def find_photos(q, limit):
    """(the newest matches, how many there are). Matches file names only."""
    rows = _photo_rows(q=q)[0]
    return _photo_items(rows[:limit]), len(rows)


@staff_member_required
def gallery_view(request):
    """All vault photos and videos, newest first; undated items come last."""
    from wagtail.models import Collection

    from .models import VaultImage

    kind, source, year, q, collection = (
        request.GET.get(k, "").strip().replace("\x00", "") for k in ("type", "source", "year", "q", "collection"))
    rows, hidden = _photo_rows(kind, source, q, collection)
    years = {row[3].year for row in rows if row[3]}
    undated = sum(1 for row in rows if not row[3])
    if year:
        rows = [row for row in rows if (str(row[3].year) == year if row[3] else year == "none")]
    page = Paginator(rows, GALLERY_PAGE_SIZE).get_page(request.GET.get("page"))

    def query(*drop):
        params = request.GET.copy()
        for name in ("page", *drop):
            params.pop(name, None)
        return params.urlencode()

    response = render(request, "media_vault/gallery.html", {
        "title": "Photos", "items": _photo_items(list(page)), "page_obj": page, "total": len(rows),
        "years": sorted(years, reverse=True), "undated": undated, "hidden": hidden,
        "hidden_collection": Collection.objects.filter(name__in=GALLERY_HIDDEN_COLLECTIONS).first(),
        "kind": kind, "source": source, "year": year, "q": q,
        "sources": VaultImage._meta.get_field("source_type").choices,
        "collections": Collection.objects.order_by("path"), "collection": collection,
        "query": query(), "query_type": query("type"), "query_year": query("year"),
    })
    patch_cache_control(response, private=True, no_store=True)
    return response


@staff_member_required
def photo_view(request, image_id):
    """A full-size JPEG of a picture browsers can't show. Nothing is saved: the web server may serve
    saved renditions without sign-in, and the original stays as it is."""
    from wagtail.images.models import Filter

    from .models import VaultImage

    image = get_object_or_404(VaultImage, pk=image_id)
    jpeg = io.BytesIO()
    try:
        Filter(spec=FULL_SIZE_JPEG).run(image, jpeg)
    except Exception as exc:  # missing, damaged or in a format we can't read either
        logger.warning("Picture %s can't be shown", image_id, exc_info=True)
        raise Http404("This picture can't be shown") from exc
    response = HttpResponse(jpeg.getvalue(), content_type="image/jpeg")
    patch_cache_control(response, private=True, max_age=3600)
    return response


@staff_member_required
def stream_view(request, media_id):
    """Video or audio with HTTP Range support, so players can seek."""
    from .models import VaultMedia

    media = get_object_or_404(VaultMedia, pk=media_id)
    path = media.file.path
    if not os.path.isfile(path):
        raise Http404("File missing")
    size = os.path.getsize(path)
    content_type = mimetypes.guess_type(path)[0] or "application/octet-stream"
    match = re.fullmatch(r"bytes=(\d*)-(\d*)", request.headers.get("Range", "").strip())
    if not match or not any(match.groups()):
        response = FileResponse(open(path, "rb"), content_type=content_type)
        response["Accept-Ranges"] = "bytes"
        return response

    first, last = match.groups()
    if first:
        start, end = int(first), min(int(last), size - 1) if last else size - 1
    else:  # "bytes=-500": the last 500 bytes
        start, end = max(size - int(last), 0), size - 1
    if start > end:
        return HttpResponse(status=416, headers={"Content-Range": f"bytes */{size}"})

    def chunks():
        left = end - start + 1
        with open(path, "rb") as f:
            f.seek(start)
            while left > 0 and (data := f.read(min(STREAM_CHUNK, left))):
                left -= len(data)
                yield data

    return StreamingHttpResponse(chunks(), status=206, content_type=content_type, headers={
        "Accept-Ranges": "bytes",
        "Content-Length": str(end - start + 1),
        "Content-Range": f"bytes {start}-{end}/{size}",
    })


@staff_member_required
def document_by_id(request, document_id):
    """/documents/<id>/ → Wagtail's own /documents/<id>/<filename> link."""
    from .models import VaultDocument

    return redirect(get_object_or_404(VaultDocument, pk=document_id).url)


@staff_member_required
def review_view(request):
    return render(request, "media_vault/review.html", {"kind": "video" if request.GET.get("type") == "video" else "image"})


@staff_member_required
def vault_ops(request):
    from .models import VaultImage, VaultMedia, MediaDecision
    from google_media_backup.models import DriveAsset

    images_total = VaultImage.objects.count()
    images_keep = VaultImage.objects.filter(keep=True).count()
    images_delete = VaultImage.objects.filter(keep=False).count()
    images_undecided = VaultImage.objects.filter(keep__isnull=True).count()

    media_total = VaultMedia.objects.count()
    media_keep = VaultMedia.objects.filter(keep=True).count()
    media_delete = VaultMedia.objects.filter(keep=False).count()
    media_undecided = VaultMedia.objects.filter(keep__isnull=True).count()

    drive_verified = DriveAsset.objects.filter(state="VERIFIED").count()
    drive_imported = VaultImage.objects.filter(source_type="drive").count() + \
                     VaultMedia.objects.filter(source_type="drive").count()

    ctx = {
        "title": "Media Vault Ops",
        "images_total": images_total,
        "images_keep": images_keep,
        "images_delete": images_delete,
        "images_undecided": images_undecided,
        "media_total": media_total,
        "media_keep": media_keep,
        "media_delete": media_delete,
        "media_undecided": media_undecided,
        "drive_verified": drive_verified,
        "drive_imported": drive_imported,
        "decisions_total": MediaDecision.objects.count(),
    }
    return render(request, "media_vault/vault_ops.html", ctx)
