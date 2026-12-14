import re
import unittest
from unittest.mock import Mock, patch
from urllib.request import Request

from bot import Bot, DeezLoad, Telegram, TelegramAudio, lyric_messages
from services import (
    GoogleTranslation, Jamendo, MusicBrainz, Musixmatch, ServiceError, SpotifyRedirects,
    Track, spotify_track_link,
)


TRACK = Track("Moon River", "Sample Artist", 180)
SPOTIFY_URL = "https://open.spotify.com/track/4uLU6hMCjMI75M1A2tKUQC"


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
        self.assertEqual(bridge.audio(TRACK), TelegramAudio("document", "right", None))
        self.assertIsNone(bridge.pending)

    def test_pasted_spotify_link_goes_directly_to_deezload_and_lyrics_reply_to_file(self):
        self.api.call.return_value = {"message_id": 91}
        with patch.object(self.bot.catalog, "recording_for_url", return_value=None), patch(
            "bot.Spotify.title", return_value=TRACK.title,
        ), patch.object(
            self.bot.deezload, "audio", return_value=TelegramAudio("audio", "deez-file", TRACK),
        ) as deezload, patch.object(self.bot, "find_lyrics") as lyrics:
            self.bot.handle(user_message(text=SPOTIFY_URL + "?si=tracking", message_id=5))
        deezload.assert_called_once_with(Track(TRACK.title, ""), SPOTIFY_URL)
        self.assertEqual(self.api.call.call_args.args[0], "sendAudio")
        self.assertEqual(self.api.call.call_args.kwargs["audio"], "deez-file")
        self.assertEqual(self.api.call.call_args.kwargs["reply_parameters"]["message_id"], 5)
        lyrics.assert_called_once_with(42, 91, TRACK)

    def test_spotify_without_deezload_uses_jamendo_when_recording_is_known(self):
        with patch.object(self.bot.catalog, "recording_for_url", return_value=TRACK), patch.object(
            self.bot.jamendo, "match", return_value=None,
        ) as jamendo, patch.object(self.bot, "find_lyrics") as lyrics:
            self.bot.handle(user_message(text=SPOTIFY_URL, message_id=5))
        jamendo.assert_called_once_with(TRACK)
        self.assertEqual(self.api.text.call_args.kwargs["reply_to"], 5)
        self.assertEqual(self.api.text.call_args.kwargs["keyboard"][0][0]["url"], SPOTIFY_URL)
        lyrics.assert_called_once_with(42, 81, TRACK)

    def test_unsupported_spotify_link_never_enters_name_search(self):
        self.bot.handle(user_message(text="https://open.spotify.com/album/4uLU6hMCjMI75M1A2tKUQC", message_id=5))
        self.bot.worker.submit.assert_not_called()
        self.assertEqual(self.api.text.call_args.kwargs["reply_to"], 5)

    def test_deezload_receives_exact_spotify_track_url(self):
        bridge = DeezLoad(self.api, True)

        def send(*args):
            bridge.receive({
                "from": {"id": 55, "is_bot": True, "username": "DeezLoadApp"},
                "chat": {"id": 55, "type": "private"},
                "message_id": 12,
                "caption": SPOTIFY_URL,
                "audio": {"file_id": "right", "title": TRACK.title, "performer": TRACK.artist, "duration": 180},
            })
            return {"message_id": 10}

        self.api.text.side_effect = send
        self.assertEqual(bridge.audio(None, SPOTIFY_URL), TelegramAudio("audio", "right", TRACK))
        self.api.text.assert_called_once_with("@DeezLoadApp", SPOTIFY_URL)


class ProviderTests(unittest.TestCase):
    def test_spotify_shares_are_normalized(self):
        self.assertEqual(spotify_track_link("Listen: " + SPOTIFY_URL + "?si=x"), SPOTIFY_URL)
        self.assertEqual(spotify_track_link(SPOTIFY_URL.replace("/track/", "/intl-de/track/")), SPOTIFY_URL)
        self.assertEqual(spotify_track_link("spotify:track:" + SPOTIFY_URL.rsplit("/", 1)[-1]), SPOTIFY_URL)
        self.assertEqual(spotify_track_link("https://spotify.link/abcdefgh?si=example"), "https://spotify.link/abcdefgh")
        self.assertIsNone(spotify_track_link("https://open.spotify.com.example/track/4uLU6hMCjMI75M1A2tKUQC"))

    def test_short_spotify_redirect_cannot_connect_to_other_hosts(self):
        handler = SpotifyRedirects()
        request = Request("https://spotify.link/abcdefgh")
        with self.assertRaises(ServiceError):
            handler.redirect_request(request, None, 302, "", {}, "https://example.com/redirect")
        target = handler.redirect_request(request, None, 302, "", {}, SPOTIFY_URL + "?si=ignored")
        self.assertEqual(target.full_url, SPOTIFY_URL)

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
