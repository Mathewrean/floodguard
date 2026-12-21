from datetime import datetime, timedelta, timezone
from unittest.mock import patch
from xml.etree import ElementTree

from django.core.cache import cache
from django.test import Client, SimpleTestCase, override_settings

from core.official_advisories import FEED_URL, _fetch_xml, official_snapshot, refresh_official_advisories


NOW = datetime(2026, 12, 21, 15, tzinfo=timezone.utc)
FIRST = "https://meteo.go.ke/api/cap/12345678-1234-1234-1234-123456789abc.xml"
SECOND = FIRST.replace("123456789abc", "123456789aaa")
SENT = "2026-12-21T13:00:00+00:00"
FROM = "director@meteo.go.ke"


def bulletin(identifier, kind="Alert", sent=SENT, expiry="2026-12-22T18:00:00+03:00",
             references="", public="https://meteo.go.ke/weather-warnings/rain-test/", status="Actual"):
    return ElementTree.fromstring(f"""
      <alert xmlns="urn:oasis:names:tc:emergency:cap:1.2">
        <identifier>{identifier}</identifier><sender>{FROM}</sender><sent>{sent}</sent>
        <status>{status}</status><scope>Public</scope><msgType>{kind}</msgType>
        <references>{references}</references>
        <info><language>en</language><headline>Rain advisory</headline><severity>Moderate</severity>
          <onset>2026-12-21T16:05:00+03:00</onset><expires>{expiry}</expires>
          <instruction>Avoid crossing flooded roads.</instruction><web>{public}</web>
          <area><areaDesc>Test area</areaDesc></area>
        </info>
      </alert>
    """)


@override_settings(CACHES={"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}})
class OfficialAdvisoryTests(SimpleTestCase):
    def setUp(self):
        cache.clear()

    def refresh(self, documents):
        rss = ElementTree.fromstring("<rss><channel>" + "".join(
            "<item><link>" + url + "</link></item>" for url in documents
        ) + "</channel></rss>")
        with patch("core.official_advisories._fetch_xml", side_effect={FEED_URL: rss, **documents}.__getitem__):
            return refresh_official_advisories(NOW)

    def test_live_window_source_attribution_and_stale_cache(self):
        result = self.refresh({FIRST: bulletin("one")})
        self.assertEqual(result["advisories"][0]["headline"], "Rain advisory")
        self.assertEqual(result["advisories"][0]["areas"], ["Test area"])
        self.assertEqual(official_snapshot(NOW + timedelta(minutes=21))["state"], "unavailable")
        self.assertEqual(official_snapshot(NOW + timedelta(minutes=21))["advisories"], [])

    def test_expiration_excludes_old_records(self):
        result = self.refresh({FIRST: bulletin("one", expiry="2026-12-21T17:59:59+03:00")})
        self.assertEqual(result["state"], "current")
        self.assertEqual(result["advisories"], [])

    def test_cancel_and_update_remove_previous_bulletin(self):
        refs = f"{FROM},old,{SENT}"
        for kind, expected in [("Cancel", 0), ("Update", 1)]:
            with self.subTest(kind=kind):
                result = self.refresh({FIRST: bulletin("old"), SECOND: bulletin(
                    "new", kind=kind, references=refs, sent="2026-12-21T13:15:00+00:00")})
                self.assertEqual(len(result["advisories"]), expected)

    def test_future_effective_bulletin_is_not_current(self):
        item = bulletin("one")
        ns = "{urn:oasis:names:tc:emergency:cap:1.2}"
        ElementTree.SubElement(item.find(ns + "info"), ns + "effective").text = "2026-12-21T16:00:00+00:00"
        self.assertEqual(self.refresh({FIRST: item})["advisories"], [])

    def test_untrusted_detail_link_fails_closed_and_test_alert_is_not_public(self):
        self.assertEqual(self.refresh({FIRST: bulletin("test", status="Test")})["advisories"], [])
        self.assertEqual(self.refresh({"https://example.org/alert.xml": None})["state"], "unavailable")

    def test_unsafe_public_destination_uses_original_kmd_document(self):
        result = self.refresh({FIRST: bulletin("test", public="javascript:alert(1)")})
        self.assertEqual(result["advisories"][0]["source_url"], FIRST)

    def test_doctype_not_parsed(self):
        with patch("core.official_advisories.requests.get") as get:
            response = get.return_value.__enter__.return_value
            response.status_code = 200
            response.iter_content.return_value = [b'<!DOCTYPE rss><rss />']
            with self.assertRaises(ValueError):
                _fetch_xml(FEED_URL)
            self.assertFalse(get.call_args.kwargs["allow_redirects"])

    def test_map_render_does_not_fetch_and_is_not_replayable_from_cache(self):
        self.refresh({FIRST: bulletin("one")})
        with patch("core.official_advisories.timezone.now", return_value=NOW), patch(
            "core.official_advisories.requests.get"
        ) as get:
            response = Client().get("/gis/")
        self.assertContains(response, "Official Kenya Met advisories")
        self.assertContains(response, "Avoid crossing flooded roads.")
        self.assertIn("no-store", response["Cache-Control"])
        get.assert_not_called()
