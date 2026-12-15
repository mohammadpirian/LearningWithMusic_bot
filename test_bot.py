import re
import unittest
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit
from urllib.request import Request

from bot import Bot, Telegram, lyric_messages
from services import (
    AudioRedirects, GoogleTranslation, InternetArchive, Jamendo, LRCLib, Lyrics, MusicBrainz, Musixmatch,
    ServiceError, Spotify, SpotifyRedirects, Track, direct_audio_link, spotify_track_link,
)


TRACK = Track("Moon River", "Sample Artist", 180)
SPOTIFY_URL = "https://open.spotify.com/track/4uLU6hMCjMI75M1A2tKUQC"
DOOR_URL = "https://open.spotify.com/track/3dj4wgM3cPeuLwMNHDuBon"
ARCHIVE_ITEM = {
    "identifier": "sample-moon-river", "title": f"{TRACK.artist} - {TRACK.title}", "creator": TRACK.artist,
}
ARCHIVE_RECORD = {
    "metadata": {**ARCHIVE_ITEM, "licenseurl": "https://creativecommons.org/licenses/by/4.0/"},
    "files": [{"name": "Moon River.mp3", "size": "1234", "length": "3:00.25", "source": "original"}],
}


def user_message(**fields):
    return {"message": {"chat": {"type": "private", "id": 42}, "from": {"id": 42}, **fields}}


class FlowTests(unittest.TestCase):
    def setUp(self):
        self.api = Mock()
        self.api.text.return_value = {"message_id": 81}
        self.api.audio.return_value = {"message_id": 82}
        self.bot = Bot(self.api, {
            "TELEGRAM_USER_ID": "42", "JAMENDO_CLIENT_ID": "sample",
            "MUSIXMATCH_API_KEY": "sample", "GOOGLE_TRANSLATE_API_KEY": "sample", "LRCLIB_ENABLED": "false",
        })
        self.bot.worker = Mock()
        self.bot.worker.submit.side_effect = lambda function, *args: function(*args)

    @patch("services.time.sleep", lambda _: None)
    @patch("services.request_json")
    @patch.object(Jamendo, "download", return_value=b"example mp3")
    def test_name_selection_with_jamendo_and_lyrics_replying_to_audio(self, download, request):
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
        with (
            patch.object(self.bot.jamendo, "match", return_value=None),
            patch.object(self.bot.archive, "match", return_value=None),
            patch.object(self.bot.musixmatch, "lyrics", return_value=None),
        ):
            self.bot.deliver(42, TRACK)
        track, lyrics = self.api.text.call_args_list
        self.assertIn("open.spotify.com/search/", track.kwargs["keyboard"][0][0]["url"])
        google_url = track.kwargs["keyboard"][1][0]["url"]
        self.assertEqual(parse_qs(urlsplit(google_url).query)["q"], ['"Moon River" "Sample Artist" official download'])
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

    def test_spotify_without_keys_sends_archive_audio_and_replies_with_lyrics(self):
        self.bot.jamendo.client_id = ""
        with (
            patch.object(self.bot.catalog, "recording_for_url", return_value=None),
            patch.object(Spotify, "title", return_value=TRACK.title),
            patch.object(Spotify, "artist", return_value=TRACK.artist),
            patch.object(self.bot.archive, "lookup", side_effect=[{"response": {"docs": [ARCHIVE_ITEM]}}, ARCHIVE_RECORD]),
            patch.object(self.bot.archive, "download", return_value=b"archive mp3") as download,
            patch.object(self.bot, "find_lyrics") as lyrics,
        ):
            self.bot.handle(user_message(text=SPOTIFY_URL + "?si=tracking", message_id=5))
        self.assertEqual(download.call_args.args[0].url, "https://archive.org/download/sample-moon-river/Moon%20River.mp3")
        self.assertEqual(self.api.audio.call_args.args[2], b"archive mp3")
        self.assertIn("creativecommons.org", self.api.audio.call_args.args[3])
        self.assertEqual(self.api.audio.call_args.args[4][0][0]["url"], SPOTIFY_URL)
        self.assertEqual(self.api.audio.call_args.kwargs["reply_to"], 5)
        lyrics.assert_called_once_with(42, 82, Track(TRACK.title, TRACK.artist))

    def test_archive_title_search_is_used_when_musicbrainz_is_unavailable(self):
        with (
            patch.object(self.bot.catalog, "search", side_effect=ServiceError("MusicBrainz", 503)),
            patch.object(self.bot.archive, "lookup", return_value={"response": {"docs": [ARCHIVE_ITEM]}}) as lookup,
        ):
            self.bot.handle(user_message(text=TRACK.title, message_id=5))
        self.assertIn('title:"Moon River" OR creator:"Moon River"', lookup.call_args.kwargs["params"]["q"])
        self.assertIn(TRACK.label, self.api.text.call_args.kwargs["keyboard"][0][0]["text"])

    def test_artist_and_title_can_skip_catalog_and_fall_back_to_archive(self):
        with (
            patch.object(self.bot.catalog, "search") as search,
            patch.object(self.bot.jamendo, "match", side_effect=ServiceError("Jamendo", 503)),
            patch.object(self.bot.archive, "lookup", side_effect=[{"response": {"docs": [ARCHIVE_ITEM]}}, ARCHIVE_RECORD]),
            patch.object(self.bot.archive, "download", return_value=b"archive mp3"),
            patch.object(self.bot, "find_lyrics"),
        ):
            self.bot.handle(user_message(text=f"{TRACK.artist} - {TRACK.title}", message_id=5))
        search.assert_not_called()
        self.assertEqual(self.api.audio.call_args.kwargs["reply_to"], 5)

    def test_spotify_without_file_or_lyrics_key_offers_google(self):
        self.bot.jamendo.client_id = ""
        self.bot.musixmatch.key = ""
        with (
            patch.object(self.bot.catalog, "recording_for_url", return_value=None),
            patch.object(Spotify, "title", return_value="The Door"),
            patch.object(Spotify, "artist", return_value="Teddy Swims"),
            patch.object(self.bot.archive, "match", return_value=None),
        ):
            self.bot.handle(user_message(text=DOOR_URL + "?si=tracking", message_id=5))
        self.api.text.assert_called_once()
        self.assertIn("The Door — Teddy Swims", self.api.text.call_args.args[1])
        self.assertIn("www.google.com", self.api.text.call_args.kwargs["keyboard"][1][0]["url"])
        self.assertEqual(self.api.text.call_args.kwargs["reply_to"], 5)

    def test_direct_audio_uses_telegram_and_lyrics_reply_to_sent_file(self):
        self.api.call.return_value = {"message_id": 91, "audio": {
            "title": TRACK.title, "performer": TRACK.artist, "duration": TRACK.duration,
        }}
        url = "https://files.example.org/track.m4a?token=sample"
        with patch.object(self.bot, "find_lyrics") as lyrics:
            self.bot.handle(user_message(text=f"Audio: {url}", message_id=5))
        self.api.call.assert_called_once_with(
            "sendAudio", chat_id=42, audio=url, request_timeout=35,
            reply_parameters={"message_id": 5, "allow_sending_without_reply": True},
        )
        lyrics.assert_called_once_with(42, 91, TRACK)

    def test_telegram_failure_for_direct_audio_returns_a_reply(self):
        self.api.call.side_effect = ServiceError("Telegram", 400)
        self.bot.handle(user_message(text="https://files.example.org/track.mp3", message_id=5))
        self.api.text.assert_called_once()
        self.assertEqual(self.api.text.call_args.kwargs["reply_to"], 5)

    def test_unsupported_links_never_enter_name_search(self):
        for url in (
            "https://open.spotify.com/album/4uLU6hMCjMI75M1A2tKUQC",
            "https://example.org/song.html",
        ):
            with self.subTest(url=url):
                self.bot.handle(user_message(text=url, message_id=5))
                self.assertEqual(self.api.text.call_args.kwargs["reply_to"], 5)
        self.bot.worker.submit.assert_not_called()

    def test_free_lyrics_and_offline_translation_work_without_api_keys(self):
        self.bot.musixmatch.key = ""
        self.bot.translator.key = ""
        self.bot.lrclib.enabled = True
        with patch.object(self.bot.lrclib, "lyrics", return_value=Lyrics("First line\nSecond line", "LRCLIB")):
            with patch.object(self.bot.local_translator, "translate", return_value=["خط اول", "خط دوم"]):
                self.bot.find_lyrics(42, 91, TRACK)
        self.assertEqual(self.api.text.call_args.kwargs["reply_to"], 91)
        self.assertRegex(self.api.text.call_args.args[1], re.compile("First line.*خط اول.*Second line.*خط دوم", re.S))


class ProviderTests(unittest.TestCase):
    @patch.object(LRCLib, "is_english", return_value=True)
    @patch("services.request_json")
    def test_lrclib_matches_artist_title_and_duration_before_fetching_text(self, request, is_english):
        summary = {"trackName": TRACK.title, "artistName": TRACK.artist, "duration": 180, "hasPlainLyrics": True}
        request.side_effect = [
            [{**summary, "id": 1, "artistName": "Cover artist"}, {**summary, "id": 2, "duration": 215},
             {**summary, "id": 3}],
            {**summary, "plainLyrics": "First line\nSecond line"},
        ]
        lyrics = LRCLib("https://example.com").lyrics(TRACK)
        self.assertEqual(lyrics.text, "First line\nSecond line")
        self.assertTrue(request.call_args.args[1].endswith("/api/get/3"))

    @patch("services.urlopen")
    def test_spotify_reads_artist_links_from_the_track_embed(self, open_url):
        response = open_url.return_value.__enter__.return_value
        response.geturl.return_value = DOOR_URL.replace("/track/", "/embed/track/")
        response.read.return_value = b"""
            <a href="https://open.spotify.com/artist/33qOK5uJ8AR2xuQQAhHump?go=1"><span>Teddy</span> Swims</a>
            <a href="/artist/33qOK5uJ8AR2xuQQAhHump">Teddy Swims</a>
            <a href="https://example.com/artist/33qOK5uJ8AR2xuQQAhHumq">Unrelated performer</a>
        """
        self.assertEqual(Spotify.artist(DOOR_URL), "Teddy Swims")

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

    def test_archive_rejects_unlicensed_restricted_and_different_recordings(self):
        archive = InternetArchive()
        for metadata, files in (
            ({"licenseurl": "https://example.org/licenses/by/4.0/"}, {}),
            ({"access-restricted-item": "true"}, {}),
            ({}, {"length": "4:02"}),
            ({}, {"size": "49000001"}),
            ({}, {"title": "Different recording"}),
            ({}, {"name": "../Moon River.mp3"}),
        ):
            with self.subTest(metadata=metadata, file=files):
                record = {
                    "metadata": {**ARCHIVE_RECORD["metadata"], **metadata},
                    "files": [{**ARCHIVE_RECORD["files"][0], **files}],
                }
                self.assertIsNone(archive.file_for_track(record, ARCHIVE_ITEM["identifier"], TRACK))

    def test_archive_uses_exact_file_metadata_when_the_item_has_multiple_songs(self):
        record = {
            "metadata": {**ARCHIVE_RECORD["metadata"], "title": "Moon River and More"},
            "files": [
                {"name": "01.mp3", "title": TRACK.title, "size": "1234", "length": "180.25"},
                {"name": "02.mp3", "title": "Another Song", "size": "1234"},
            ],
        }
        match = InternetArchive().file_for_track(record, ARCHIVE_ITEM["identifier"], TRACK)
        self.assertEqual(match.url, "https://archive.org/download/sample-moon-river/01.mp3")

    def test_archive_download_redirects_stay_within_archive(self):
        handler = AudioRedirects("Internet Archive", "archive.org")
        request = Request("https://archive.org/download/sample-moon-river/song.mp3")
        with self.assertRaises(ServiceError):
            handler.redirect_request(request, None, 302, "", {}, "https://archive.org.example/song.mp3")
        url = "https://ia800000.us.archive.org/items/sample-moon-river/song.mp3"
        redirected = handler.redirect_request(request, None, 302, "", {}, url)
        self.assertEqual(redirected.full_url, url)

    def test_direct_audio_links_preserve_query_and_reject_local_or_non_audio_urls(self):
        url = "https://files.example.org/track.MP3?download=1"
        self.assertEqual(direct_audio_link(f"Listen: {url}#file"), url)
        self.assertIsNone(direct_audio_link(TRACK.title))
        for link in ("http://127.0.0.1/track.mp3", "https://example.org/page?file=track.mp3", url + " " + url[:-1]):
            with self.subTest(link=link), self.assertRaises(ValueError):
                direct_audio_link(link)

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
