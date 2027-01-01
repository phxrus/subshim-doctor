"""HTTP, Navidrome, and Subshim client tests (no live network)."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from pathlib import Path

import pytest

from subshim_doctor.http import (
    HttpResponse,
    RateLimiter,
    RequestFailure,
    RetryPolicy,
    TransportError,
    get_with_retries,
    parse_retry_after,
)
from subshim_doctor.navidrome import NavidromeClient, NavidromeError
from subshim_doctor.subshim import SubshimAuthError, SubshimClient, SubshimError
from tests.conftest import (
    FakeTransport,
    failed_envelope,
    json_response,
    make_library_handler,
    ok_envelope,
)


def make_clients(
    transport: FakeTransport,
) -> tuple[NavidromeClient, SubshimClient]:
    limiter = RateLimiter(100000.0)
    nav = NavidromeClient(
        base_url="http://nav.example",
        username="nav-user",
        password="nav-secret-pw",
        transport=transport,
        limiter=limiter,
        timeout=5.0,
        sleep=lambda _seconds: None,
    )
    sub = SubshimClient(
        base_url="http://sub.example",
        username="sub-user",
        password="sub-secret-pw",
        transport=transport,
        limiter=limiter,
        timeout=5.0,
        sleep=lambda _seconds: None,
    )
    return nav, sub


def test_navidrome_request_params_and_pagination_over_500_albums(
    tmp_path: Path,
) -> None:
    albums: dict[str, list[dict[str, object]]] = {
        f"album-{index}": [] for index in range(501)
    }
    albums["album-0"] = [
        {
            "id": "song-1",
            "path": str(tmp_path / "music" / "a.flac"),
            "title": "Title",
            "artist": "Artist",
            "isrc": [" usabc1200001 ", ""],
            "musicBrainzId": "ABCDEF01-2345-6789-ABCD-EF0123456789",
        },
        {
            "Id": "song-2",
            "Path": str(tmp_path / "music" / "b.mp3"),
            "Title": "Second",
            "Artist": "Artist",
            "ISRC": "USABC1200002",
        },
    ]
    albums["album-500"] = [{"id": "song-2", "path": "/dup.mp3"}]
    transport = FakeTransport(make_library_handler(albums))
    nav, _ = make_clients(transport)

    songs = nav.fetch_library()

    assert [song.song_id for song in songs] == ["song-1", "song-2"]
    first = songs[0]
    assert first.isrcs == frozenset({"USABC1200001"})
    assert first.music_brainz_id == "abcdef01-2345-6789-abcd-ef0123456789"
    assert first.title == "Title"
    second = songs[1]
    assert second.isrcs == frozenset({"USABC1200002"})
    assert second.music_brainz_id is None

    list_calls = transport.params_for("/rest/getAlbumList2")
    assert [call["offset"] for call in list_calls] == ["0", "500"]
    for params in list_calls:
        assert params["type"] == "alphabeticalByName"
        assert params["size"] == "500"
        assert params["u"] == "nav-user"
        assert params["p"] == "nav-secret-pw"
        assert params["v"] == "1.16.1"
        assert params["c"] == "subshim-doctor"
        assert params["f"] == "json"
    album_calls = transport.params_for("/rest/getAlbum")
    assert len(album_calls) == 501
    assert album_calls[0]["id"] == "album-0"


def test_navidrome_empty_albums_and_missing_song_list(tmp_path: Path) -> None:
    transport = FakeTransport(
        lambda url, params: ok_envelope({"albumList2": {"album": []}})
    )
    nav, _ = make_clients(transport)
    assert nav.fetch_library() == []
    assert transport.params_for("/rest/getAlbum") == []

    def album_without_songs(url: str, params: Mapping[str, str]) -> HttpResponse:
        if url.endswith("/rest/getAlbumList2"):
            return ok_envelope({"albumList2": {"album": [{"id": "a1"}]}})
        return ok_envelope({"album": {"id": "a1"}})

    transport = FakeTransport(album_without_songs)
    nav, _ = make_clients(transport)
    assert nav.fetch_library() == []


def test_navidrome_missing_required_fields_fail_closed() -> None:
    transport = FakeTransport(
        lambda url, params: ok_envelope({"albumList2": {"album": [{}]}})
    )
    nav, _ = make_clients(transport)
    with pytest.raises(NavidromeError, match="missing required string field"):
        nav.fetch_library()

    def album_with_song(song: dict[str, object]) -> FakeTransport:
        def handler(url: str, params: Mapping[str, str]) -> HttpResponse:
            if url.endswith("/rest/getAlbumList2"):
                return ok_envelope({"albumList2": {"album": [{"id": "a1"}]}})
            if url.endswith("/rest/getAlbum"):
                return ok_envelope({"album": {"id": "a1", "song": [song]}})
            raise AssertionError(url)

        return FakeTransport(handler)

    nav, _ = make_clients(album_with_song({"id": "s1"}))
    with pytest.raises(NavidromeError, match="has no path"):
        nav.fetch_library()

    nav, _ = make_clients(album_with_song({"path": "/x.flac"}))
    with pytest.raises(NavidromeError, match="missing required string field"):
        nav.fetch_library()

    def missing_album(url: str, params: Mapping[str, str]) -> HttpResponse:
        if url.endswith("/rest/getAlbumList2"):
            return ok_envelope({"albumList2": {"album": [{"id": "a1"}]}})
        return ok_envelope({})

    nav, _ = make_clients(FakeTransport(missing_album))
    with pytest.raises(NavidromeError, match="missing album object"):
        nav.fetch_library()


def test_navidrome_authentication_and_http_errors() -> None:
    transport = FakeTransport(lambda url, params: failed_envelope(41, "bad login"))
    nav, _ = make_clients(transport)
    with pytest.raises(NavidromeError, match="authentication failed"):
        nav.fetch_library()

    calls = {"count": 0}

    def failing(url: str, params: Mapping[str, str]) -> HttpResponse:
        calls["count"] += 1
        return json_response({"error": "oops"}, status=500)

    transport = FakeTransport(failing)
    nav, _ = make_clients(transport)
    with pytest.raises(NavidromeError, match="HTTP 500 after 3 attempts") as excinfo:
        nav.fetch_library()
    assert calls["count"] == 3
    assert "nav-secret-pw" not in str(excinfo.value)


def test_subshim_search3_params_and_candidate_parsing() -> None:
    def handler(url: str, params: Mapping[str, str]) -> HttpResponse:
        assert url == "http://sub.example/rest/search3"
        return ok_envelope(
            {
                "searchResult3": {
                    "song": [
                        {
                            "id": "yandex:track:789",
                            "isrc": " usabc1200001 ",
                            "musicBrainzId": "ABCDEF01-2345-6789-ABCD-EF0123456789",
                            "suffix": " FLAC ",
                            "contentType": "Audio/FLAC",
                            "bitRate": 1411000,
                            "samplingRate": 44100,
                            "bitDepth": 16,
                        },
                        {
                            "id": "zvuk:track:1",
                            "bitRate": 0,
                            "samplingRate": "bad",
                            "bitDepth": 16.5,
                        },
                    ]
                }
            }
        )

    transport = FakeTransport(handler)
    _, sub = make_clients(transport)
    candidates = sub.search3("Artist Title")

    params = transport.params_for("/rest/search3")[0]
    assert params["query"] == "Artist Title"
    assert params["songCount"] == "10"
    assert params["songOffset"] == "0"
    assert params["u"] == "sub-user"
    assert params["p"] == "sub-secret-pw"

    first = candidates[0]
    assert first.subshim_id == "yandex:track:789"
    assert first.provider == "yandex"
    assert first.isrc == "USABC1200001"
    assert first.music_brainz_id == "abcdef01-2345-6789-abcd-ef0123456789"
    assert first.suffix_hint == "flac"
    assert first.content_type_hint == "audio/flac"
    assert first.bitrate_kbps_hint == pytest.approx(1411.0)
    assert first.sample_rate_hz_hint == 44100
    assert first.bit_depth_hint == 16

    second = candidates[1]
    assert second.provider == "zvuk"
    assert second.isrc is None
    assert second.music_brainz_id is None
    assert second.bitrate_kbps_hint is None
    assert second.sample_rate_hz_hint is None
    assert second.bit_depth_hint is None


def test_subshim_search3_malformed_and_auth_and_http_errors() -> None:
    def run(handler: Callable[[str, Mapping[str, str]], HttpResponse]) -> SubshimClient:
        transport = FakeTransport(handler)
        _, sub = make_clients(transport)
        return sub

    sub = run(lambda url, params: ok_envelope({}))
    assert sub.search3("q") == []
    sub = run(lambda url, params: failed_envelope(41, "bad login"))
    with pytest.raises(SubshimAuthError):
        sub.search3("q")
    sub = run(lambda url, params: json_response({"x": 1}, status=404))
    with pytest.raises(SubshimError) as excinfo:
        sub.search3("q")
    assert excinfo.value.category == "http 404"
    sub = run(lambda url, params: ok_envelope({"searchResult3": {"song": [{}]}}))
    with pytest.raises(SubshimError, match="no id"):
        sub.search3("q")
    sub = run(lambda url, params: ok_envelope({"searchResult3": {"song": ["bad"]}}))
    with pytest.raises(SubshimError, match="not an object"):
        sub.search3("q")
    sub = run(
        lambda url, params: HttpResponse(
            status=200, headers={}, body=b"<html>not json</html>"
        )
    )
    with pytest.raises(SubshimError, match="not valid JSON"):
        sub.search3("q")


def test_rate_limiter_uses_fake_clock_and_sleep() -> None:
    now = {"value": 0.0}
    sleeps: list[float] = []

    def clock() -> float:
        return now["value"]

    def sleep(seconds: float) -> None:
        sleeps.append(seconds)
        now["value"] += seconds

    limiter = RateLimiter(2.0, clock=clock, sleep=sleep)
    limiter.acquire()
    limiter.acquire()
    limiter.acquire()
    assert sleeps == [0.5, 0.5]
    assert now["value"] == 1.0


def test_retries_429_retry_after_and_5xx_bounded() -> None:
    sleeps: list[float] = []
    responses = [
        HttpResponse(status=429, headers={"Retry-After": "3"}, body=b""),
        HttpResponse(status=503, headers={}, body=b""),
        HttpResponse(status=200, headers={}, body=b"ok"),
    ]
    transport = FakeTransport(lambda url, params: responses.pop(0))
    limiter = RateLimiter(100000.0)
    response = get_with_retries(
        transport,
        limiter,
        "http://x.example/rest",
        {},
        1.0,
        sleep=sleeps.append,
        policy=RetryPolicy(max_retries=2),
    )
    assert response.body == b"ok"
    assert sleeps == [3.0, 1.0]
    assert len(transport.calls) == 3

    calls = {"count": 0}

    def always_500(url: str, params: Mapping[str, str]) -> HttpResponse:
        calls["count"] += 1
        return HttpResponse(status=500, headers={}, body=b"")

    transport = FakeTransport(always_500)
    sleeps.clear()
    with pytest.raises(RequestFailure, match="HTTP 500 after 3 attempts"):
        get_with_retries(
            transport,
            limiter,
            "http://x.example/rest",
            {},
            1.0,
            sleep=sleeps.append,
            policy=RetryPolicy(max_retries=2),
        )
    assert calls["count"] == 3
    assert sleeps == [0.5, 1.0]

    transport = FakeTransport(lambda url, params: HttpResponse(404, {}, b""))
    with pytest.raises(RequestFailure) as excinfo:
        get_with_retries(
            transport, limiter, "http://x.example/rest", {}, 1.0, sleep=sleeps.append
        )
    assert excinfo.value.category == "http 404"
    assert len(transport.calls) == 1


def test_transport_error_and_retry_after_parsing() -> None:
    def boom(url: str, params: Mapping[str, str]) -> HttpResponse:
        raise TransportError("request timed out", category="timeout")

    transport = FakeTransport(boom)
    with pytest.raises(RequestFailure) as excinfo:
        get_with_retries(
            transport,
            RateLimiter(100000.0),
            "http://x.example/rest",
            {},
            1.0,
            sleep=lambda _seconds: None,
        )
    assert excinfo.value.category == "timeout"
    assert parse_retry_after("12.5") == 12.5
    assert parse_retry_after("999") == 300.0
    assert parse_retry_after("bad") is None
    assert parse_retry_after("-1") is None
    assert parse_retry_after(None) is None
