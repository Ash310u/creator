"""find_images: licence filtering, the numbered sheet, downloads and credits (no network)."""

import json
from io import BytesIO

import pytest
from PIL import Image

from videotoolkit import images
from videotoolkit.project import ProjectError


def _jpeg(w=400, h=300):
    buf = BytesIO()
    Image.new("RGB", (w, h), (90, 120, 200)).save(buf, "JPEG")
    return buf.getvalue()


NASA = {"collection": {"items": [{"data": [{"nasa_id": "PIA1", "title": "Galaxy", "photographer": "NASA/JPL"}],
                                  "links": [{"href": "https://x/PIA1~thumb.jpg", "render": "image", "width": 320},
                                            {"href": "https://x/PIA1~large.jpg", "render": "image", "width": 1920, "height": 1080},
                                            {"href": "https://x/PIA1~orig.tif", "render": "image", "width": 6000}]}]}}
WIKI = {"query": {"pages": {
    "1": {"index": 1, "title": "File:Shared.jpg", "imageinfo": [{"url": "https://w/a.jpg", "thumburl": "https://w/a_t.jpg",
          "descriptionurl": "https://w/File:Shared.jpg", "width": 3000, "height": 2000,
          "extmetadata": {"LicenseShortName": {"value": "CC BY-SA 4.0"}}}]},
    "2": {"index": 2, "title": "File:Free.jpg", "imageinfo": [{"url": "https://w/b.jpg", "thumburl": "https://w/b_t.jpg",
          "descriptionurl": "https://w/File:Free.jpg", "width": 3000, "height": 2000,
          "extmetadata": {"LicenseShortName": {"value": "CC BY 2.0"}, "Artist": {"value": "<a href='x'>Ann Lee</a>"}}}]}}}}
OPENVERSE = {"results": [{"title": "Small", "url": "https://o/s.jpg", "thumbnail": "https://o/s_t", "license": "cc0",
                          "creator": "Bo", "width": 500, "height": 400, "foreign_landing_url": "https://o/s"}]}


@pytest.fixture()
def fake_web(monkeypatch):
    def get_json(url):
        if "nasa" in url:
            return NASA
        if "wikimedia" in url:
            return WIKI
        return OPENVERSE

    monkeypatch.setattr(images, "_get_json", get_json)
    monkeypatch.setattr(images, "_get", lambda url, timeout=20: _jpeg())


def test_search_keeps_only_usable_licences_and_sizes(workdir, fake_web):
    text, sheet = images.search("galaxy", count=10, min_width=1000)
    assert "1. Galaxy - nasa, NASA (public domain), 1920x1080" in text  # JPEG preferred over the TIFF original
    assert "Free" in text and "Shared" not in text  # share-alike is dropped
    assert "Small" not in text  # narrower than min_width
    assert sheet.exists()


def test_download_saves_names_and_credits(workdir, fake_web):
    images.search("galaxy")
    out = images.download([1, 2], ["galaxy", "free photo"])
    assert "galaxy.jpg (400x300)" in out and "credit required" in out
    credits = json.loads((workdir / "assets" / "images" / "credits.json").read_text())
    assert credits["free_photo"]["credit"] == '"Free" by Ann Lee, CC BY 2.0, https://w/File:Free.jpg'
    assert credits["galaxy"]["credit_required"] is False
    with pytest.raises(ProjectError, match="not in the last search"):
        images.download([9])


def test_one_source_failing_is_reported_not_fatal(workdir, monkeypatch):
    def get_json(url):
        if "openverse" in url:
            raise TimeoutError()
        return NASA if "nasa" in url else WIKI

    monkeypatch.setattr(images, "_get_json", get_json)
    monkeypatch.setattr(images, "_get", lambda url, timeout=20: _jpeg())
    text, _ = images.search("galaxy")
    assert "openverse unavailable" in text and "Galaxy" in text


def test_several_queries_one_sheet_and_failed_download_is_reported(workdir, fake_web, monkeypatch):
    text, sheet = images.search(["galaxy", "nebula"], count=6)
    assert "'galaxy', 'nebula'" in text and sheet.exists()
    assert text.count("Galaxy - nasa") == 1  # duplicates across queries are dropped

    def flaky(url, timeout=20):
        if "PIA1" in url:
            raise images.urllib.error.URLError("timed out")
        return _jpeg()

    monkeypatch.setattr(images, "_get", flaky)
    out = images.download([1, 2], ["galaxy", "free"])
    assert "Couldn't download" in out and "timed out" in out and "free.jpg" in out


def test_wikimedia_downloads_a_jpeg_rendition_of_huge_or_tiff_originals(monkeypatch):
    page = {"query": {"pages": {"1": {"index": 1, "title": "File:Big.tif", "imageinfo": [{
        "url": "https://upload/x/Big.tif", "thumburl": "https://upload/thumb/x/Big.tif/lossy-page1-320px-Big.tif.jpg",
        "descriptionurl": "https://w/File:Big.tif", "width": 7000, "height": 3500,
        "extmetadata": {"LicenseShortName": {"value": "CC BY 4.0"}}}]}}}}
    monkeypatch.setattr(images, "_get_json", lambda url: page)
    c = images.search_wikimedia("big", 5)[0]
    assert c.full.endswith("lossy-page1-3840px-Big.tif.jpg") and (c.width, c.height) == (3840, 1920)
