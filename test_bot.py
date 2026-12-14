import re
import unittest
from unittest.mock import Mock, patch

from bot import Bot, DeezLoad, Telegram, lyric_messages
from services import GoogleTranslation, Jamendo, MusicBrainz, Musixmatch, ServiceError, Track


TRACK = Track("Moon River", "Sample Artist", 180)


def user_message(**fields):
    return {"message": {"chat": {"type": "private", "id": 42}, "from": {"id": 42}, **fields}}


class FlowTests(unittest.TestCase):
    def setUp(self):
        self.api = Mock()
        self.api.text.return_value = {"message_id": 81}
        self.api.audio.return_value = {"message_id": 82}
        self.bot = Bot(self.api, {
            "TELEGRAM_USER_ID": "42", "JAMENDO_CLIENT_ID": "sample",
            "MUSIXMATCH_API_KEY": "sample", "GOOGLE_TRANSLATE_API_KEY": "sample",
        })
        self.bot.worker = Mock()
        self.bot.worker.submit.side_effect = lambda function, *args: function(*args)

    @patch("services.time.sleep", lambda _: None)
    @patch("services.request_json")
    @patch.object(Jamendo, "download", return_value=b"example mp3")
    def test_search_selection_fallback_and_lyrics_are_anchored_to_audio(self, download, request):
        request.side_effect = [
            {"recordings": [{"title": TRACK.title, "length": 180000, "artist-credit": [{"name": TRACK.artist}]}]},
            {"recordings": []},
            {"headers": {"status": "success"}, "results": [{
                "id": "11", "name": TRACK.title, "artist_name": TRACK.artist, "duration": 180,
                "audiodownload": "https://prod-1.storage.jamendo.com/download/track/11/mp32/",
                "audiodownload_allowed": True,
            }]},
            {"message": {"header": {"status_code": 200}, "body": {"track": {
                "track_name": TRACK.title, "artist_name": TRACK.artist, "track_id": 123,
            }}}},
            {"message": {"header": {"status_code": 200}, "body": {"lyrics": {
                "lyrics_body": "First line\nSecond line", "lyrics_language": "en",
            }}}},
            {"data": {"translations": [{"translatedText": "خط اول"}, {"translatedText": "خط دوم"}]}},
        ]
        self.bot.handle(user_message(text=TRACK.artist, message_id=1))
        button = self.api.text.call_args.kwargs["keyboard"][0][0]
        self.assertIn(TRACK.title, button["text"])
        self.bot.handle({"callback_query": {
            "id": "callback", "data": button["callback_data"], "from": {"id": 42},
            "message": {"chat": {"id": 42, "type": "private"}},
        }})
        download.assert_called_once()
        self.assertEqual(self.api.audio.call_args.args[2], b"example mp3")
        self.assertEqual(self.api.text.call_args.kwargs["reply_to"], 82)
        body = self.api.text.call_args.args[1]
        self.assertRegex(body, re.compile("First line.*خط اول.*Second line.*خط دوم", re.S))
        self.assertEqual(request.call_args.kwargs["payload"]["q"], ["First line", "Second line"])

    def test_no_audio_keeps_spotify_and_lyrics_paths_open(self):
        with patch.object(self.bot.jamendo, "match", return_value=None), patch.object(
            self.bot.musixmatch, "lyrics", return_value=None,
        ):
            self.bot.deliver(42, TRACK)
        track, lyrics = self.api.text.call_args_list
        self.assertIn("open.spotify.com/search/", track.kwargs["keyboard"][0][0]["url"])
        self.assertEqual(lyrics.kwargs["reply_to"], 81)
        self.api.audio.assert_not_called()

    def test_forwarded_audio_lookup_uses_audio_message_and_metadata(self):
        with patch.object(self.bot, "find_lyrics") as lookup:
            self.bot.handle(user_message(message_id=7, audio={
                "file_id": "test", "title": TRACK.title, "performer": TRACK.artist, "duration": 180,
            }))
        lookup.assert_called_once_with(42, 7, TRACK)

    def test_expired_result_cannot_start_delivery(self):
        self.bot.handle({"callback_query": {
            "id": "expired", "data": "old:0", "from": {"id": 42},
            "message": {"chat": {"id": 42, "type": "private"}},
        }})
        self.bot.worker.submit.assert_not_called()
        self.api.call.assert_called_once()

    def test_deezload_uses_only_corresponding_audio(self):
        bridge = DeezLoad(self.api, True)
        reply = {
            "from": {"id": 55, "is_bot": True, "username": "DeezLoadApp"},
            "chat": {"id": 55, "type": "private"},
        }

        def send(*args):
            bridge.receive({**reply, "message_id": 12, "reply_to_message": {"message_id": 9},
                            "document": {"file_id": "wrong", "file_name": "sample.flac"}})
            bridge.receive({**reply, "message_id": 13, "reply_to_message": {"message_id": 10},
                            "document": {"file_id": "right", "file_name": "sample.flac"}})
            return {"message_id": 10}

        self.api.text.side_effect = send
        self.assertEqual(bridge.audio(TRACK), ("document", "right"))
        self.assertIsNone(bridge.pending)


class ProviderTests(unittest.TestCase):
    @patch("services.time.sleep", lambda _: None)
    @patch("services.request_json", return_value={"recordings": []})
    def test_search_supports_title_and_artist_fields_and_escapes_query(self, request):
        self.assertEqual(MusicBrainz("").search('Moon "River"'), [])
        self.assertEqual(
            [call.kwargs["params"]["query"] for call in request.call_args_list],
            [r'recording:"Moon \"River\""', r'artist:"Moon \"River\""'],
        )

    @patch("services.time.sleep")
    @patch("services.request_json", side_effect=[ServiceError("MusicBrainz", 503, "3"), {"recordings": []}])
    def test_search_retries_temporary_musicbrainz_failure(self, request, sleep):
        self.assertEqual(MusicBrainz("").search_field('recording:"Moon River"'), [])
        self.assertEqual(request.call_count, 2)
        self.assertGreater(sleep.call_args.args[0], 2.9)

    @patch("services.request_json")
    def test_jamendo_rejects_non_downloadable_and_unrelated_tracks(self, request):
        candidate = {"id": "11", "name": TRACK.title, "artist_name": TRACK.artist, "duration": 180}
        url = "https://files.jamendo.com/track.mp3"
        request.return_value = {"headers": {"status": "success"}, "results": [
            {**candidate, "audiodownload_allowed": False, "audiodownload": url},
            {**candidate, "audiodownload_allowed": True, "audiodownload": url, "duration": 210},
        ]}
        self.assertIsNone(Jamendo("sample").match(TRACK))

    def test_musixmatch_does_not_pass_preview_lyrics_to_translation(self):
        provider = Musixmatch("sample")
        with patch.object(provider, "lookup", side_effect=[
            {"track": {"track_id": 1, "track_name": TRACK.title, "artist_name": TRACK.artist}},
            {"lyrics": {"lyrics_language": "en", "lyrics_body": "A line\n\n*******\nPreview"}},
        ]):
            self.assertIsNone(provider.lyrics(TRACK))

    def test_translation_rejects_missing_line(self):
        with patch("services.request_json", return_value={"data": {"translations": []}}):
            with self.assertRaises(ServiceError):
                GoogleTranslation("sample").translate(["line"])

    def test_lyrics_with_emoji_are_split_below_telegram_limit(self):
        parts = lyric_messages("💫" * 2500 + "\nSecond line", ["ترجمه", "خط دوم"])
        self.assertTrue(all(len(part.encode("utf-16-le")) // 2 <= 3800 for part in parts))
        self.assertEqual(sum(part.count("💫") for part in parts), 2500)
        self.assertIn("خط دوم", parts[-1])

    @patch("bot.request_json", return_value={"ok": True, "result": []})
    def test_long_poll_has_distinct_api_and_http_timeouts(self, request):
        Telegram("sample").call("getUpdates", timeout=25, request_timeout=35)
        self.assertEqual(request.call_args.kwargs["payload"]["timeout"], 25)
        self.assertEqual(request.call_args.kwargs["timeout"], 35)

    @patch("bot.request_json", return_value={"ok": True, "result": {"message_id": 9}})
    def test_audio_upload_has_binary_file_and_keyboard(self, request):
        Telegram("sample").audio(42, TRACK, b"\x00\x01\xff", "Jamendo", [[{"text": "source", "url": "https://example.com"}]])
        payload = request.call_args.kwargs["payload"]
        self.assertIn(b'name="audio"; filename="track.mp3"\r\nContent-Type: audio/mpeg\r\n\r\n\x00\x01\xff', payload)
        self.assertIn(b'name="reply_markup"', payload)


if __name__ == "__main__":
    unittest.main()
