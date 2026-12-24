import json
import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

import main


def profile(total="1,234", more=False):
    metrics = "".join(f'<td class="gsc_rsb_std">{value}</td>'
                      for value in (total, "456", "12", "10", "15", "12"))
    return f"""
        <div id="gsc_prf_in">Test Author</div>
        <table id="gsc_rsb_st"><tr>{metrics}</tr></table>
        <table><tr class="gsc_a_tr">
          <td><a class="gsc_a_at" href="/citations?citation_for_view=user%3Apaper">A &amp; B</a></td>
          <td><a class="gsc_a_ac" href="">12</a></td>
          <td class="gsc_a_y">2025</td>
        </tr></table>
        <button id="gsc_bpf_more" {'' if more else 'disabled'}></button>"""


class ScholarTests(unittest.TestCase):
    @patch("main.urlopen")
    def test_profile_and_badge_use_all_time_count(self, urlopen):
        response = urlopen.return_value.__enter__.return_value
        response.headers.get_content_charset.return_value = "iso-8859-1"
        response.read.return_value = profile(more=True).replace(">12</a>", "></a>").encode("iso-8859-1")
        author = main.get_author("user")
        urlopen.assert_called_once()
        self.assertEqual(urlopen.call_args.args[0].full_url,
                         "https://scholar.google.com/citations?user=user&hl=en&pagesize=100")
        self.assertFalse(author["publications_complete"])
        with tempfile.TemporaryDirectory() as tmp:
            main.write_results(author, Path(tmp))
            data = json.loads((Path(tmp) / "gs_data.json").read_text())
            badge = json.loads((Path(tmp) / "gs_data_shieldsio.json").read_text())
        self.assertEqual(data["citedby"], 1234)
        self.assertEqual(data["citedby5y"], 456)
        self.assertEqual(badge, {"schemaVersion": 1, "label": "citations", "message": "1234"})
        self.assertEqual(data["publications"]["user:paper"]["bib"]["title"], "A & B")
        self.assertEqual(data["publications"]["user:paper"]["num_citations"], 0)

    @patch("main.fetch_page")
    def test_reject_incomplete_or_wrong_profiles(self, fetch):
        for html in ("<title>CAPTCHA</title>", profile(""), profile("0"),
                     profile().replace("user%3A", "other%3A"), profile().replace("gsc_a_tr", "missing")):
            with self.subTest(html=html), self.assertRaises(ValueError):
                fetch.return_value = html
                main.get_author("user")

    @patch("main.fetch_page", return_value=profile() + profile().split("</table>", 1)[1])
    def test_reject_duplicate_publications(self, fetch):
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            main.get_author("user")
        fetch.assert_called_once_with("user")

    @patch("main.urlopen", side_effect=HTTPError("", 403, "Forbidden", {}, None))
    def test_stop_on_forbidden(self, urlopen):
        with self.assertRaises(HTTPError):
            main.get_author("user")
        urlopen.assert_called_once()

    @patch("main.time.sleep")
    @patch("main.urlopen")
    def test_retry_server_error_but_stop_on_rate_limit(self, urlopen, sleep):
        urlopen.side_effect = [HTTPError("", status, "", {}, None) for status in (503, 429)]
        with self.assertRaises(HTTPError) as error:
            main.fetch_page("user")
        self.assertEqual(error.exception.code, 429)
        sleep.assert_called_once_with(5)


class RefreshTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.previous = Path(tmp.name) / "gs_data.json"
        self.snapshot = Path(tmp.name) / "scholar.json"
        self.profile = {"scholar_id": "user", "updated": "2026-09-04T14:00:00+00:00", "citedby": 416,
                        "publications": {"user:paper": {"num_citations": 10}}}
        self.previous.write_text(json.dumps(self.profile))
        self.snapshot.write_text(json.dumps({"citedby": 534, "updated": "2026-12-01T14:00:00+00:00"}))

    def refresh(self):
        return main.refresh("user", self.previous, self.snapshot)

    @patch("main.badge_count")
    @patch("main.fetch_page", return_value=profile("530"))
    def test_direct_profile_wins_even_after_a_decrease(self, fetch, badge):
        data = self.refresh()
        self.assertEqual(data["citedby"], 530)
        self.assertEqual(data["citedby_source"], "google_scholar")
        self.assertEqual(data["profile_updated"], data["updated"])
        main.write_snapshot(data, self.snapshot)
        self.assertEqual(json.loads(self.snapshot.read_text()), {
            "scholar_id": "user", "updated": data["updated"], "citedby": 530,
        })
        badge.assert_not_called()

    @patch("main.fetch_page", side_effect=HTTPError("", 429, "", {}, None))
    @patch("main.badge_count", return_value=534)
    def test_rate_limit_syncs_newer_direct_snapshot_once(self, badge, fetch):
        previous = dict(self.profile, citedby=536, updated="2026-12-22T15:59:11+00:00")
        self.previous.write_text(json.dumps(previous))
        snapshot = {"scholar_id": "user", "citedby": 537, "updated": "2026-12-24T02:53:47+00:00"}
        main.write_snapshot(snapshot, self.snapshot)
        data = self.refresh()
        self.assertEqual(data["citedby_source"], "google_scholar_snapshot")
        self.assertEqual(data["citedby"], 537)
        self.assertEqual(data["updated"], snapshot["updated"])
        self.assertEqual(data["profile_updated"], previous["updated"])
        self.assertEqual(data["publications"], previous["publications"])
        main.write_results(data, self.previous.parent)
        for cached in (534, 537):
            badge.return_value = cached
            with self.assertRaises(main.NoNewData):
                self.refresh()
            self.assertEqual(json.loads(self.previous.read_text()), data)
        badge.return_value = 538
        self.assertEqual(self.refresh()["citedby"], 538)

    @patch("main.fetch_page", side_effect=TimeoutError)
    @patch("main.badge_count")
    def test_reject_snapshot_from_other_author(self, badge, fetch):
        main.write_snapshot(dict(self.profile, scholar_id="someone_else"), self.snapshot)
        with self.assertRaisesRegex(ValueError, "Snapshot belongs to a different"):
            self.refresh()
        badge.assert_not_called()

    @patch("main.fetch_page", side_effect=TimeoutError)
    @patch("main.badge_count", return_value=535)
    def test_newer_published_total_takes_precedence_over_snapshot(self, badge, fetch):
        self.previous.write_text(json.dumps(dict(self.profile, citedby=541, updated="2026-12-02T00:00:00+00:00")))
        with self.assertRaisesRegex(ValueError, "lower"):
            self.refresh()
        self.assertEqual(json.loads(self.previous.read_text())["citedby"], 541)

    @patch("main.fetch_page", side_effect=HTTPError("", 429, "", {}, None))
    @patch("main.badge_count", return_value=535)
    def test_first_badge_cannot_claim_a_profile_refresh(self, badge, fetch):
        self.previous.unlink()
        data = self.refresh()
        self.assertEqual(data["citedby"], 535)
        self.assertIsNone(data["profile_updated"])
        self.assertEqual(data["publications"], {})

    @patch("main.urlopen")
    def test_forbidden_then_badge_preserves_papers_and_profile_date(self, urlopen):
        for count in ("534", "537"):
            badge = {"schemaVersion": 1, "label": "Citations", "message": count}
            urlopen.side_effect = [HTTPError("", 403, "", {}, None), BytesIO(json.dumps(badge).encode())]
            data = self.refresh()
            self.assertEqual(data["citedby"], int(count))
            self.assertEqual(data["citedby_source"], "google_scholar_badge")
            self.assertEqual(data["profile_updated"], self.profile["updated"])
            self.assertEqual(data["publications"], self.profile["publications"])
            main.write_results(data, self.previous.parent)
            self.assertEqual(json.loads((self.previous.parent / "gs_data_shieldsio.json").read_text())["message"], count)

    @patch("main.fetch_page", return_value="<title>Sorry...</title>")
    @patch("main.urlopen")
    def test_reject_invalid_or_stale_badge(self, urlopen, fetch):
        for message in ("Rate limit", "not found", "0", "416", "53x", "-10"):
            with self.subTest(message=message), self.assertRaises(ValueError):
                badge = {"schemaVersion": 1, "label": "Citations", "message": message}
                urlopen.return_value = BytesIO(json.dumps(badge).encode())
                self.refresh()
        self.assertEqual(json.loads(self.previous.read_text()), self.profile)

    @patch("main.fetch_page", side_effect=TimeoutError)
    def test_reject_mismatched_profile(self, fetch):
        self.previous.write_text(json.dumps(dict(self.profile, scholar_id="other")))
        with self.assertRaisesRegex(ValueError, "different Scholar profile"):
            self.refresh()
