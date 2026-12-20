import os
import unittest
from unittest.mock import patch

import httpx

from creator_tracker.config import SourceConfig
from creator_tracker.sources import fetch_source


@patch.dict(os.environ, {"BLIPBIRD_API_KEY": "new", "TWITTERAPI_IO_KEY": "old"}, clear=True)
@patch("creator_tracker.sources.httpx.get")
class XSourceTests(unittest.TestCase):
    def test_timeline_uses_nested_tweets_and_ignores_old_override(self, get):
        source = SourceConfig(id="x", name="X", type="blipbird_user", user_id="42",
                              include_replies=True, api_key_env="TWITTERAPI_IO_KEY")
        get.return_value.json.return_value = {"data": {"tweets": [
            {"id": "1", "author": {"userName": "alice"}, "text": "hello"}
        ]}}
        self.assertEqual(fetch_source(source)[0].url, "https://x.com/alice/status/1")
        get.assert_called_once_with(
            "https://api.blipbird.com/twitter/user/last_tweets",
            headers={"x-api-key": "new"}, params={"userId": "42", "includeReplies": "true"},
            timeout=30, follow_redirects=False,
        )

    def test_search_limits_locally_and_legacy_stays_separate(self, get):
        source = SourceConfig(id="q", name="Query", type="blipbird_search", query="AI",
                              query_type="Top", max_items=1)
        get.return_value.json.return_value = {"tweets": [{"id": "1"}, {"id": "2"}],
                                              "has_next_page": True, "next_cursor": "more"}
        self.assertEqual(len(fetch_source(source)), 1)
        self.assertEqual(get.call_count, 1)
        self.assertEqual(get.call_args.args[0], "https://api.blipbird.com/twitter/tweet/advanced_search")
        self.assertEqual(get.call_args.kwargs["params"], {"query": "AI", "queryType": "Top"})
        fetch_source(source.model_copy(update={"type": "twitterapi_search"}))
        self.assertEqual(get.call_args.kwargs["headers"], {"x-api-key": "old"})
        self.assertTrue(get.call_args.args[0].startswith("https://api.twitterapi.io/"))

    def test_missing_key_and_failed_read_never_fall_back(self, get):
        source = SourceConfig(id="x", name="X", type="blipbird_user", username="alice")
        with patch.dict(os.environ, {"BLIPBIRD_API_KEY": ""}):
            with self.assertRaisesRegex(ValueError, "BLIPBIRD_API_KEY"):
                fetch_source(source)
        get.assert_not_called()
        get.return_value.raise_for_status.side_effect = httpx.HTTPError("failed")
        with self.assertRaises(httpx.HTTPError):
            fetch_source(source)
        self.assertEqual(get.call_count, 1)
