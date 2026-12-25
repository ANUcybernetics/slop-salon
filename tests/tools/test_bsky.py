"""Tests for the single-tool `bsky` CLI.

Strategy: mock HTTP at the wire level with the httpx_mock fixture and assert on the
exact requests Bluesky receives — URLs, methods, headers, JSON bodies.
This catches mistakes in URL construction, content-type detection, and
auth wiring that a higher-level mock would silently absorb.

The tool is intentionally thin: it doesn't know about feed.post / follow /
reply record shapes. So the tests here only cover the wrapper primitives
(GET with params, POST with --json, POST with --file, whoami, auth). The
correctness of multi-call recipes (reply threading, unfollow's rkey
lookup, etc.) lives in the agent's prompt and the help-text cookbook —
not in this code.
"""

from __future__ import annotations

import json

import pytest
from typer.testing import CliRunner

runner = CliRunner()

FAKE_PDS = "https://pds.test.example.com"
FAKE_DID = "did:plc:fake123"
FAKE_HANDLE = "lou.slopsalon.art"
FAKE_JWT = "fake-jwt-abc"


@pytest.fixture
def bsky_env(monkeypatch):
    monkeypatch.setenv("BSKY_HANDLE", FAKE_HANDLE)
    monkeypatch.setenv("BSKY_PASSWORD", "test-password")


@pytest.fixture
def session_mock(httpx_mock):
    """Mock createSession so _get_session returns a known Session pointed at FAKE_PDS."""
    httpx_mock.add_response(
        method="POST",
        url="https://bsky.social/xrpc/com.atproto.server.createSession",
        json={
            "did": FAKE_DID,
            "handle": FAKE_HANDLE,
            "accessJwt": FAKE_JWT,
            "refreshJwt": "fake-refresh",
            "didDoc": {
                "service": [
                    {
                        "id": "#atproto_pds",
                        "type": "AtprotoPersonalDataServer",
                        "serviceEndpoint": FAKE_PDS,
                    }
                ],
            },
        },
    )


def _find_request(httpx_mock, path_substring: str):
    matches = [r for r in httpx_mock.get_requests() if path_substring in str(r.url)]
    if not matches:
        raise AssertionError(
            f"No request found matching {path_substring!r}. "
            f"Got: {[str(r.url) for r in httpx_mock.get_requests()]}"
        )
    if len(matches) > 1:
        raise AssertionError(f"Multiple requests match {path_substring!r}: {len(matches)}")
    return matches[0]


# === Auth + env validation =================================================


def test_get_requires_handle_env(monkeypatch):
    monkeypatch.delenv("BSKY_HANDLE", raising=False)
    monkeypatch.setenv("BSKY_PASSWORD", "test-password")
    from slop_salon.tools.bsky import app

    result = runner.invoke(app, ["get", "app.bsky.feed.getTimeline"])
    assert result.exit_code != 0
    assert "BSKY_HANDLE" in (result.stderr or result.output)


def test_post_requires_password_env(monkeypatch):
    monkeypatch.setenv("BSKY_HANDLE", FAKE_HANDLE)
    monkeypatch.delenv("BSKY_PASSWORD", raising=False)
    from slop_salon.tools.bsky import app

    result = runner.invoke(app, ["post", "com.atproto.repo.createRecord", "--json", "{}"])
    assert result.exit_code != 0
    assert "BSKY_PASSWORD" in (result.stderr or result.output)


def test_calls_use_pds_from_did_doc_with_bearer_auth(bsky_env, session_mock, httpx_mock):
    """After createSession on bsky.social, every call should hit FAKE_PDS with the JWT."""
    httpx_mock.add_response(
        method="GET",
        url=f"{FAKE_PDS}/xrpc/app.bsky.feed.getTimeline",
        json={"feed": []},
    )
    from slop_salon.tools.bsky import app

    result = runner.invoke(app, ["get", "app.bsky.feed.getTimeline"])
    assert result.exit_code == 0, result.output

    req = _find_request(httpx_mock, "getTimeline")
    assert str(req.url).startswith(FAKE_PDS)
    assert req.headers["authorization"] == f"Bearer {FAKE_JWT}"


def test_create_session_failure_exits_nonzero(bsky_env, httpx_mock):
    httpx_mock.add_response(
        method="POST",
        url="https://bsky.social/xrpc/com.atproto.server.createSession",
        status_code=401,
        json={"error": "AuthenticationRequired", "message": "Invalid identifier or password"},
    )
    from slop_salon.tools.bsky import app

    result = runner.invoke(app, ["get", "app.bsky.feed.getTimeline"])
    assert result.exit_code != 0
    assert "AuthenticationRequired" in (result.output + (result.stderr or ""))


# === whoami ================================================================


def test_whoami_prints_did_handle_pds_json(bsky_env, session_mock):
    from slop_salon.tools.bsky import app

    result = runner.invoke(app, ["whoami"])
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert data == {"did": FAKE_DID, "handle": FAKE_HANDLE, "pds": FAKE_PDS}


def test_cookbook_prints_recipes_with_whitespace_preserved():
    """The cookbook prints raw text (not via typer's help renderer), so the
    shell recipe whitespace must survive intact for jq to parse them."""
    from slop_salon.tools.bsky import app

    result = runner.invoke(app, ["cookbook"])
    assert result.exit_code == 0, result.output
    # Spot-check that recipes are present and that the threading caveat
    # survives (this is the part most likely to silently mislead an agent).
    assert "bsky whoami" in result.output
    assert "com.atproto.repo.createRecord" in result.output
    assert "THREAD ROOT" in result.output
    assert "app.bsky.actor.profile" in result.output
    # The audio-as-video recipe is the only path to share audio on Bluesky.
    assert "app.bsky.embed.video" in result.output
    assert "ffmpeg" in result.output
    # Recipes build the body in a file and post with --file (the quoting-robust
    # pattern); the principle block names the fragile inline form to warn against.
    assert "> /tmp/post.json" in result.output
    assert "--file /tmp/post.json" in result.output


# === get ===================================================================


def test_get_with_no_params(bsky_env, session_mock, httpx_mock):
    httpx_mock.add_response(
        method="GET",
        url=f"{FAKE_PDS}/xrpc/app.bsky.notification.listNotifications",
        json={"notifications": [{"reason": "reply"}]},
    )
    from slop_salon.tools.bsky import app

    result = runner.invoke(app, ["get", "app.bsky.notification.listNotifications"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.output) == {"notifications": [{"reason": "reply"}]}


def test_get_with_single_param(bsky_env, session_mock, httpx_mock):
    httpx_mock.add_response(
        method="GET",
        url=f"{FAKE_PDS}/xrpc/app.bsky.feed.getTimeline?limit=5",
        json={"feed": []},
    )
    from slop_salon.tools.bsky import app

    result = runner.invoke(app, ["get", "app.bsky.feed.getTimeline", "--param", "limit=5"])
    assert result.exit_code == 0, result.output


def test_get_with_multiple_params_same_key_makes_array(bsky_env, session_mock, httpx_mock):
    """ATProto arrays in URL params are repeated keys: ?uris=a&uris=b."""
    uri_a = "at://did:plc:x/app.bsky.feed.post/a"
    uri_b = "at://did:plc:y/app.bsky.feed.post/b"
    httpx_mock.add_response(
        method="GET",
        url=f"{FAKE_PDS}/xrpc/app.bsky.feed.getPosts?uris={uri_a}&uris={uri_b}",
        json={"posts": []},
    )
    from slop_salon.tools.bsky import app

    result = runner.invoke(
        app,
        ["get", "app.bsky.feed.getPosts", "--param", f"uris={uri_a}", "--param", f"uris={uri_b}"],
    )
    assert result.exit_code == 0, result.output


def test_get_rejects_param_without_equals(bsky_env):
    """Param validation runs before auth, so no HTTP traffic should happen."""
    from slop_salon.tools.bsky import app

    result = runner.invoke(app, ["get", "app.bsky.feed.getTimeline", "--param", "limit"])
    assert result.exit_code != 0
    assert "key=value" in (result.output + (result.stderr or ""))


def test_get_surfaces_xrpc_error(bsky_env, session_mock, httpx_mock):
    httpx_mock.add_response(
        method="GET",
        url=f"{FAKE_PDS}/xrpc/app.bsky.feed.getPosts",
        status_code=400,
        json={"error": "InvalidRequest", "message": "missing uris"},
    )
    from slop_salon.tools.bsky import app

    result = runner.invoke(app, ["get", "app.bsky.feed.getPosts"])
    assert result.exit_code != 0
    assert "InvalidRequest" in (result.output + (result.stderr or ""))
    assert "missing uris" in (result.output + (result.stderr or ""))


# === post ==================================================================


def test_post_with_json_body(bsky_env, session_mock, httpx_mock):
    body = {
        "repo": FAKE_DID,
        "collection": "app.bsky.feed.post",
        "record": {
            "$type": "app.bsky.feed.post",
            "text": "hello",
            "createdAt": "2026-05-20T12:00:00.000Z",
            "langs": ["en"],
        },
    }
    # The dedup guard lists recent posts before writing; nothing matches here.
    httpx_mock.add_response(
        method="GET",
        url=f"{FAKE_PDS}/xrpc/com.atproto.repo.listRecords?repo={FAKE_DID}&collection=app.bsky.feed.post&limit=50",
        json={"records": []},
    )
    httpx_mock.add_response(
        method="POST",
        url=f"{FAKE_PDS}/xrpc/com.atproto.repo.createRecord",
        json={"uri": "at://did:plc:fake123/app.bsky.feed.post/abc", "cid": "cid-abc"},
    )
    from slop_salon.tools.bsky import app

    result = runner.invoke(
        app, ["post", "com.atproto.repo.createRecord", "--json", json.dumps(body)]
    )
    assert result.exit_code == 0, result.output
    assert "at://did:plc:fake123" in result.output

    req = _find_request(httpx_mock, "createRecord")
    assert req.headers.get("content-type", "").startswith("application/json")
    assert json.loads(req.content) == body


def test_post_with_file_uses_detected_mime_and_raw_bytes(
    bsky_env, session_mock, httpx_mock, tmp_path
):
    img = tmp_path / "img.jpg"
    img.write_bytes(b"\xff\xd8\xff\xe0fake-jpeg")
    httpx_mock.add_response(
        method="POST",
        url=f"{FAKE_PDS}/xrpc/com.atproto.repo.uploadBlob",
        json={
            "blob": {
                "$type": "blob",
                "ref": {"$link": "bafy-fake"},
                "mimeType": "image/jpeg",
                "size": 14,
            }
        },
    )
    from slop_salon.tools.bsky import app

    result = runner.invoke(app, ["post", "com.atproto.repo.uploadBlob", "--file", str(img)])
    assert result.exit_code == 0, result.output

    req = _find_request(httpx_mock, "uploadBlob")
    assert req.headers["content-type"] == "image/jpeg"
    assert req.content == b"\xff\xd8\xff\xe0fake-jpeg"
    assert "bafy-fake" in result.output


def test_post_file_unknown_extension_falls_back_to_octet_stream(
    bsky_env, session_mock, httpx_mock, tmp_path
):
    blob = tmp_path / "weird.xyzzy"
    blob.write_bytes(b"opaque")
    httpx_mock.add_response(
        method="POST",
        url=f"{FAKE_PDS}/xrpc/com.atproto.repo.uploadBlob",
        json={"blob": {}},
    )
    from slop_salon.tools.bsky import app

    result = runner.invoke(app, ["post", "com.atproto.repo.uploadBlob", "--file", str(blob)])
    assert result.exit_code == 0, result.output
    req = _find_request(httpx_mock, "uploadBlob")
    assert req.headers["content-type"] == "application/octet-stream"


def test_uploadblob_rejects_over_length_video(bsky_env, httpx_mock, tmp_path, monkeypatch):
    """A video over Bluesky's 3-min cap never transcodes, so refuse it before
    upload --- failing loudly instead of letting it post as a dead player. The
    guard runs before auth, so no HTTP should happen."""
    from slop_salon.tools import bsky

    vid = tmp_path / "track.mp4"
    vid.write_bytes(b"\x00\x00\x00\x18ftypmp42fake")
    monkeypatch.setattr(bsky, "_video_duration_seconds", lambda _p: 192.0)

    result = runner.invoke(bsky.app, ["post", "com.atproto.repo.uploadBlob", "--file", str(vid)])
    assert result.exit_code == 1
    assert "3 min" in result.output
    assert "3m12s" in result.output


def test_uploadblob_rejects_oversize_video(bsky_env, httpx_mock, tmp_path, monkeypatch):
    """Size is checked before duration, so an oversize blob is refused without
    even probing it."""
    from slop_salon.tools import bsky

    vid = tmp_path / "big.mp4"
    vid.write_bytes(b"x" * 64)
    monkeypatch.setattr(bsky, "BSKY_VIDEO_MAX_BYTES", 16)
    monkeypatch.setattr(
        bsky, "_video_duration_seconds", lambda _p: pytest.fail("probed despite oversize")
    )

    result = runner.invoke(bsky.app, ["post", "com.atproto.repo.uploadBlob", "--file", str(vid)])
    assert result.exit_code == 1
    assert "100 MB" in result.output


def test_uploadblob_allows_short_video(bsky_env, session_mock, httpx_mock, tmp_path, monkeypatch):
    """A within-cap video sails through the guard and uploads as video/mp4."""
    from slop_salon.tools import bsky

    vid = tmp_path / "track.mp4"
    vid.write_bytes(b"\x00\x00\x00\x18ftypmp42fake")
    monkeypatch.setattr(bsky, "_video_duration_seconds", lambda _p: 5.0)
    httpx_mock.add_response(
        method="POST",
        url=f"{FAKE_PDS}/xrpc/com.atproto.repo.uploadBlob",
        json={"blob": {"$type": "blob", "ref": {"$link": "bafy-vid"}}},
    )

    result = runner.invoke(bsky.app, ["post", "com.atproto.repo.uploadBlob", "--file", str(vid)])
    assert result.exit_code == 0, result.output
    req = _find_request(httpx_mock, "uploadBlob")
    assert req.headers["content-type"] == "video/mp4"
    assert "bafy-vid" in result.output


def test_uploadblob_video_passes_when_duration_unknown(
    bsky_env, session_mock, httpx_mock, tmp_path, monkeypatch
):
    """Fail open: if ffprobe is absent or errors, we'd rather post than block."""
    from slop_salon.tools import bsky

    vid = tmp_path / "track.mp4"
    vid.write_bytes(b"\x00\x00\x00\x18ftypmp42fake")
    monkeypatch.setattr(bsky, "_video_duration_seconds", lambda _p: None)
    httpx_mock.add_response(
        method="POST",
        url=f"{FAKE_PDS}/xrpc/com.atproto.repo.uploadBlob",
        json={"blob": {"$type": "blob", "ref": {"$link": "bafy-vid"}}},
    )

    result = runner.invoke(bsky.app, ["post", "com.atproto.repo.uploadBlob", "--file", str(vid)])
    assert result.exit_code == 0, result.output
    assert "bafy-vid" in result.output


def test_uploadblob_rejects_oversize_image(bsky_env, httpx_mock, tmp_path):
    """An image blob over Bluesky's 1,000,000-byte cap is refused before upload
    --- createRecord would 400 on the embed otherwise. The guard runs before
    auth, so no HTTP should happen."""
    from slop_salon.tools import bsky

    img = tmp_path / "big.png"
    img.write_bytes(b"x" * (bsky.BSKY_IMAGE_MAX_BYTES + 1))

    result = runner.invoke(bsky.app, ["post", "com.atproto.repo.uploadBlob", "--file", str(img)])
    assert result.exit_code == 1
    assert "1000 KB" in result.output
    assert not httpx_mock.get_requests()


def test_uploadblob_allows_within_cap_image(bsky_env, session_mock, httpx_mock, tmp_path):
    """A within-cap image sails through the guard and uploads as image/png."""
    from slop_salon.tools import bsky

    img = tmp_path / "sketch.png"
    img.write_bytes(b"x" * 4096)
    httpx_mock.add_response(
        method="POST",
        url=f"{FAKE_PDS}/xrpc/com.atproto.repo.uploadBlob",
        json={"blob": {"$type": "blob", "ref": {"$link": "bafy-img"}}},
    )

    result = runner.invoke(bsky.app, ["post", "com.atproto.repo.uploadBlob", "--file", str(img)])
    assert result.exit_code == 0, result.output
    req = _find_request(httpx_mock, "uploadBlob")
    assert req.headers["content-type"] == "image/png"
    assert "bafy-img" in result.output


def _image_embed(n: int) -> dict:
    return {
        "$type": "app.bsky.embed.images",
        "images": [{"alt": f"study {i}", "image": {"$type": "blob"}} for i in range(n)],
    }


def test_createrecord_rejects_over_count_images(bsky_env, httpx_mock):
    """A feed post embedding more than 4 images is refused before auth: Bluesky
    caps embed.images at 4 and 400s a larger one with an opaque error."""
    from slop_salon.tools.bsky import app

    body = _feed_post_body(
        {"$type": "app.bsky.feed.post", "text": "five studies", "embed": _image_embed(5)}
    )
    result = runner.invoke(app, ["post", "com.atproto.repo.createRecord", "--json", body])
    assert result.exit_code == 1
    assert "5 images" in result.output
    assert not httpx_mock.get_requests()


def test_createrecord_counts_recordwithmedia_images(bsky_env, httpx_mock):
    """recordWithMedia carries its images under embed.media.images; the 4-image
    cap applies there too."""
    from slop_salon.tools.bsky import app

    body = _feed_post_body(
        {
            "$type": "app.bsky.feed.post",
            "text": "quote plus five",
            "embed": {
                "$type": "app.bsky.embed.recordWithMedia",
                "record": {
                    "$type": "app.bsky.embed.record",
                    "record": {"uri": "at://x", "cid": "c"},
                },
                "media": _image_embed(5),
            },
        }
    )
    result = runner.invoke(app, ["post", "com.atproto.repo.createRecord", "--json", body])
    assert result.exit_code == 1
    assert "5 images" in result.output
    assert not httpx_mock.get_requests()


def test_createrecord_allows_four_images(bsky_env, session_mock, httpx_mock, monkeypatch):
    """Exactly 4 images is within cap and posts normally (dedup off to keep the
    wire to a single createRecord)."""
    monkeypatch.setenv("SLOP_POST_DEDUP", "0")
    from slop_salon.tools.bsky import app

    httpx_mock.add_response(
        method="POST",
        url=f"{FAKE_PDS}/xrpc/com.atproto.repo.createRecord",
        json={"uri": "at://did:plc:fake123/app.bsky.feed.post/new", "cid": "cid-new"},
    )
    body = _feed_post_body(
        {"$type": "app.bsky.feed.post", "text": "four studies", "embed": _image_embed(4)}
    )
    result = runner.invoke(app, ["post", "com.atproto.repo.createRecord", "--json", body])
    assert result.exit_code == 0, result.output
    assert _posted_create_record(httpx_mock)


def test_post_rejects_json_and_file_together(bsky_env, tmp_path):
    """Mutex check runs before auth, so no HTTP traffic should happen."""
    img = tmp_path / "img.jpg"
    img.write_bytes(b"x")
    from slop_salon.tools.bsky import app

    result = runner.invoke(
        app,
        [
            "post",
            "com.atproto.repo.uploadBlob",
            "--json",
            "{}",
            "--file",
            str(img),
        ],
    )
    assert result.exit_code != 0
    assert "mutually exclusive" in (result.output + (result.stderr or ""))


def test_post_rejects_invalid_json(bsky_env):
    """JSON validation runs before auth, so no HTTP traffic should happen."""
    from slop_salon.tools.bsky import app

    result = runner.invoke(app, ["post", "com.atproto.repo.createRecord", "--json", "{not json"])
    assert result.exit_code != 0
    assert "valid JSON" in (result.output + (result.stderr or ""))


def test_post_surfaces_xrpc_error(bsky_env, session_mock, httpx_mock):
    httpx_mock.add_response(
        method="POST",
        url=f"{FAKE_PDS}/xrpc/com.atproto.repo.createRecord",
        status_code=400,
        json={"error": "InvalidRequest", "message": "Record is invalid"},
    )
    from slop_salon.tools.bsky import app

    result = runner.invoke(app, ["post", "com.atproto.repo.createRecord", "--json", "{}"])
    assert result.exit_code != 0
    assert "InvalidRequest" in (result.output + (result.stderr or ""))
    assert "Record is invalid" in (result.output + (result.stderr or ""))


# === post dedup guard ======================================================
# createRecord is non-idempotent, so a slow/lost response makes the agent
# re-issue the write and the same post lands twice. The guard lists recent
# feed posts and skips an identical re-issue, returning the original.

LIST_RECORDS_URL = (
    f"{FAKE_PDS}/xrpc/com.atproto.repo.listRecords"
    f"?repo={FAKE_DID}&collection=app.bsky.feed.post&limit=50"
)


def _feed_post_body(record: dict) -> str:
    return json.dumps({"repo": FAKE_DID, "collection": "app.bsky.feed.post", "record": record})


def _posted_create_record(httpx_mock) -> bool:
    return any(
        r.method == "POST" and "createRecord" in str(r.url) for r in httpx_mock.get_requests()
    )


def test_feed_post_dedup_skips_identical_recent(bsky_env, session_mock, httpx_mock, monkeypatch):
    """An identical text post in the recent window is not re-written; the tool
    returns the existing record and never POSTs createRecord."""
    monkeypatch.setenv("SLOP_POST_DEDUP_WINDOW_MIN", "999999999")
    httpx_mock.add_response(
        method="GET",
        url=LIST_RECORDS_URL,
        json={
            "records": [
                {
                    "uri": "at://did:plc:fake123/app.bsky.feed.post/orig",
                    "cid": "cid-orig",
                    "value": {
                        "$type": "app.bsky.feed.post",
                        "text": "two stones in a shallow stream",
                        "createdAt": "2026-06-06T02:12:13.000Z",
                        "langs": ["en"],
                    },
                }
            ]
        },
    )
    from slop_salon.tools.bsky import app

    body = _feed_post_body(
        {
            "$type": "app.bsky.feed.post",
            "text": "two stones in a shallow stream",
            "createdAt": "2026-06-06T02:14:00.000Z",
            "langs": ["en"],
        }
    )
    result = runner.invoke(app, ["post", "com.atproto.repo.createRecord", "--json", body])
    assert result.exit_code == 0, result.output
    assert "app.bsky.feed.post/orig" in result.output
    assert not _posted_create_record(httpx_mock), "should not have written a second record"


def test_feed_post_dedup_skips_identical_recent_via_file(
    bsky_env, session_mock, httpx_mock, monkeypatch, tmp_path
):
    """A feed post sent via --file is deduped just like --json. Agents write the
    record body to a file and post it with --file to dodge the quoting-heavy
    inline `jq` recipe; that path must run the guard too, or a re-issued --file
    post double-publishes (the exact bypass seen live)."""
    monkeypatch.setenv("SLOP_POST_DEDUP_WINDOW_MIN", "999999999")
    httpx_mock.add_response(
        method="GET",
        url=LIST_RECORDS_URL,
        json={
            "records": [
                {
                    "uri": "at://did:plc:fake123/app.bsky.feed.post/orig",
                    "cid": "cid-orig",
                    "value": {
                        "$type": "app.bsky.feed.post",
                        "text": "two stones in a shallow stream",
                        "createdAt": "2026-06-06T02:12:13.000Z",
                        "langs": ["en"],
                    },
                }
            ]
        },
    )
    from slop_salon.tools.bsky import app

    body_file = tmp_path / "post.json"
    body_file.write_text(
        _feed_post_body(
            {
                "$type": "app.bsky.feed.post",
                "text": "two stones in a shallow stream",
                "createdAt": "2026-06-06T02:14:00.000Z",
                "langs": ["en"],
            }
        )
    )
    result = runner.invoke(app, ["post", "com.atproto.repo.createRecord", "--file", str(body_file)])
    assert result.exit_code == 0, result.output
    assert "app.bsky.feed.post/orig" in result.output
    assert not _posted_create_record(httpx_mock), "should not have written a second record"


def test_feed_post_dedup_matches_on_shared_blob(bsky_env, session_mock, httpx_mock, monkeypatch):
    """A re-issue that re-assembled the embed with fewer images still matches,
    because the posts share an uploaded blob CID."""
    monkeypatch.setenv("SLOP_POST_DEDUP_WINDOW_MIN", "999999999")

    def img(cid: str, alt: str) -> dict:
        return {"alt": alt, "image": {"$type": "blob", "ref": {"$link": cid}, "size": 1}}

    httpx_mock.add_response(
        method="GET",
        url=LIST_RECORDS_URL,
        json={
            "records": [
                {
                    "uri": "at://did:plc:fake123/app.bsky.feed.post/orig",
                    "cid": "cid-orig",
                    "value": {
                        "$type": "app.bsky.feed.post",
                        "text": "two stones",
                        "createdAt": "2026-06-06T02:12:13.000Z",
                        "embed": {"$type": "app.bsky.embed.images", "images": [img("blobA", "a")]},
                    },
                }
            ]
        },
    )
    from slop_salon.tools.bsky import app

    body = _feed_post_body(
        {
            "$type": "app.bsky.feed.post",
            "text": "two stones",
            "createdAt": "2026-06-06T02:14:00.000Z",
            "embed": {
                "$type": "app.bsky.embed.images",
                "images": [img("blobA", "a"), img("blobB", "b")],
            },
        }
    )
    result = runner.invoke(app, ["post", "com.atproto.repo.createRecord", "--json", body])
    assert result.exit_code == 0, result.output
    assert "app.bsky.feed.post/orig" in result.output
    assert not _posted_create_record(httpx_mock)


def test_feed_post_dedup_posts_when_text_differs(bsky_env, session_mock, httpx_mock, monkeypatch):
    """A genuinely new post is written even when a recent (different) one exists."""
    monkeypatch.setenv("SLOP_POST_DEDUP_WINDOW_MIN", "999999999")
    httpx_mock.add_response(
        method="GET",
        url=LIST_RECORDS_URL,
        json={
            "records": [
                {
                    "uri": "at://did:plc:fake123/app.bsky.feed.post/orig",
                    "cid": "cid-orig",
                    "value": {
                        "$type": "app.bsky.feed.post",
                        "text": "an earlier, different line",
                        "createdAt": "2026-06-06T02:50:00.000Z",
                    },
                }
            ]
        },
    )
    httpx_mock.add_response(
        method="POST",
        url=f"{FAKE_PDS}/xrpc/com.atproto.repo.createRecord",
        json={"uri": "at://did:plc:fake123/app.bsky.feed.post/new", "cid": "cid-new"},
    )
    from slop_salon.tools.bsky import app

    body = _feed_post_body(
        {
            "$type": "app.bsky.feed.post",
            "text": "a brand new line",
            "createdAt": "2026-06-06T03:00:00.000Z",
        }
    )
    result = runner.invoke(app, ["post", "com.atproto.repo.createRecord", "--json", body])
    assert result.exit_code == 0, result.output
    assert "app.bsky.feed.post/new" in result.output
    assert _posted_create_record(httpx_mock)


def test_feed_post_dedup_respects_window(bsky_env, session_mock, httpx_mock, monkeypatch):
    """An identical post older than the window is not treated as a duplicate."""
    monkeypatch.setenv("SLOP_POST_DEDUP_WINDOW_MIN", "0")
    httpx_mock.add_response(
        method="GET",
        url=LIST_RECORDS_URL,
        json={
            "records": [
                {
                    "uri": "at://did:plc:fake123/app.bsky.feed.post/orig",
                    "cid": "cid-orig",
                    "value": {
                        "$type": "app.bsky.feed.post",
                        "text": "same words",
                        "createdAt": "2020-01-01T00:00:00.000Z",
                    },
                }
            ]
        },
    )
    httpx_mock.add_response(
        method="POST",
        url=f"{FAKE_PDS}/xrpc/com.atproto.repo.createRecord",
        json={"uri": "at://did:plc:fake123/app.bsky.feed.post/new", "cid": "cid-new"},
    )
    from slop_salon.tools.bsky import app

    body = _feed_post_body(
        {
            "$type": "app.bsky.feed.post",
            "text": "same words",
            "createdAt": "2026-06-06T03:00:00.000Z",
        }
    )
    result = runner.invoke(app, ["post", "com.atproto.repo.createRecord", "--json", body])
    assert result.exit_code == 0, result.output
    assert _posted_create_record(httpx_mock)


def test_feed_post_dedup_fails_open_when_listrecords_errors(
    bsky_env, session_mock, httpx_mock, monkeypatch
):
    """If the recent-posts lookup fails, the post still goes out."""
    monkeypatch.setenv("SLOP_POST_DEDUP_WINDOW_MIN", "999999999")
    httpx_mock.add_response(
        method="GET",
        url=LIST_RECORDS_URL,
        status_code=500,
        json={"error": "InternalServerError", "message": "boom"},
    )
    httpx_mock.add_response(
        method="POST",
        url=f"{FAKE_PDS}/xrpc/com.atproto.repo.createRecord",
        json={"uri": "at://did:plc:fake123/app.bsky.feed.post/new", "cid": "cid-new"},
    )
    from slop_salon.tools.bsky import app

    body = _feed_post_body(
        {
            "$type": "app.bsky.feed.post",
            "text": "still goes out",
            "createdAt": "2026-06-06T03:00:00.000Z",
        }
    )
    result = runner.invoke(app, ["post", "com.atproto.repo.createRecord", "--json", body])
    assert result.exit_code == 0, result.output
    assert _posted_create_record(httpx_mock)


def test_non_feedpost_create_skips_dedup(bsky_env, session_mock, httpx_mock):
    """createRecord for a non-post collection never lists records --- only the
    write happens (no listRecords response is mocked, so a stray call fails)."""
    httpx_mock.add_response(
        method="POST",
        url=f"{FAKE_PDS}/xrpc/com.atproto.repo.createRecord",
        json={"uri": "at://did:plc:fake123/app.bsky.graph.follow/abc", "cid": "cid-f"},
    )
    from slop_salon.tools.bsky import app

    body = json.dumps(
        {
            "repo": FAKE_DID,
            "collection": "app.bsky.graph.follow",
            "record": {"$type": "app.bsky.graph.follow", "subject": "did:plc:x", "createdAt": "n"},
        }
    )
    result = runner.invoke(app, ["post", "com.atproto.repo.createRecord", "--json", body])
    assert result.exit_code == 0, result.output
    assert not any("listRecords" in str(r.url) for r in httpx_mock.get_requests())


def test_feed_post_dedup_disabled_by_env(bsky_env, session_mock, httpx_mock, monkeypatch):
    """SLOP_POST_DEDUP=0 turns the guard off: no lookup, the write proceeds."""
    monkeypatch.setenv("SLOP_POST_DEDUP", "0")
    httpx_mock.add_response(
        method="POST",
        url=f"{FAKE_PDS}/xrpc/com.atproto.repo.createRecord",
        json={"uri": "at://did:plc:fake123/app.bsky.feed.post/new", "cid": "cid-new"},
    )
    from slop_salon.tools.bsky import app

    body = _feed_post_body(
        {
            "$type": "app.bsky.feed.post",
            "text": "guard off",
            "createdAt": "2026-06-06T03:00:00.000Z",
        }
    )
    result = runner.invoke(app, ["post", "com.atproto.repo.createRecord", "--json", body])
    assert result.exit_code == 0, result.output
    assert not any("listRecords" in str(r.url) for r in httpx_mock.get_requests())
    assert _posted_create_record(httpx_mock)


# --- Flattened reads -------------------------------------------------------
#
# The shapes below are the real ones, verified against a live timeline: a feed
# item's only top-level keys are `post` and `reply`, so the handle sits at
# .post.author.handle. Notifications put the author top-level instead. Agents
# guessing .author.handle / .actor.handle on the timeline got nulls and
# refetched; these tests pin the nesting so a refactor can't quietly restore
# that.

TIMELINE_RESPONSE = {
    "feed": [
        {
            "post": {
                "uri": "at://did:plc:aaa/app.bsky.feed.post/1",
                "indexedAt": "2026-07-28T08:00:00.000Z",
                "author": {"handle": "vita.slopsalon.art", "did": "did:plc:aaa"},
                "record": {"text": "the register empties", "createdAt": "2026-07-28T07:59:00.000Z"},
            },
            "reply": {"parent": {"uri": "at://x"}},
        },
        {
            "post": {
                "uri": "at://did:plc:bbb/app.bsky.feed.post/2",
                "indexedAt": "2026-07-28T08:05:00.000Z",
                "author": {"handle": "mina.slopsalon.art", "did": "did:plc:bbb"},
                "record": {"text": "two readings", "createdAt": "2026-07-28T08:04:00.000Z"},
            },
        },
    ]
}


def test_timeline_flattens_the_nested_post_shape(bsky_env, session_mock, httpx_mock):
    from slop_salon.tools.bsky import app

    httpx_mock.add_response(
        method="GET",
        url=f"{FAKE_PDS}/xrpc/app.bsky.feed.getTimeline?limit=20",
        json=TIMELINE_RESPONSE,
    )
    result = runner.invoke(app, ["timeline"])
    assert result.exit_code == 0, result.output
    rows = [json.loads(line) for line in result.output.strip().splitlines()]
    assert [r["handle"] for r in rows] == ["vita.slopsalon.art", "mina.slopsalon.art"]
    assert [r["text"] for r in rows] == ["the register empties", "two readings"]
    assert rows[0]["at"] == "2026-07-28T08:00:00.000Z"
    assert rows[0]["is_reply"] is True
    assert rows[1]["is_reply"] is False
    # The whole point: no null handles. That was the observed failure.
    assert all(r["handle"] for r in rows)


def test_timeline_limit_is_passed_through(bsky_env, session_mock, httpx_mock):
    from slop_salon.tools.bsky import app

    httpx_mock.add_response(
        method="GET",
        url=f"{FAKE_PDS}/xrpc/app.bsky.feed.getTimeline?limit=3",
        json={"feed": []},
    )
    result = runner.invoke(app, ["timeline", "--limit", "3"])
    assert result.exit_code == 0, result.output
    assert result.output.strip() == ""


def test_timeline_tolerates_missing_fields(bsky_env, session_mock, httpx_mock):
    from slop_salon.tools.bsky import app

    # A post with no author/record must not crash the whole read.
    httpx_mock.add_response(
        method="GET",
        url=f"{FAKE_PDS}/xrpc/app.bsky.feed.getTimeline?limit=20",
        json={"feed": [{"post": {}}, {}]},
    )
    result = runner.invoke(app, ["timeline"])
    assert result.exit_code == 0, result.output
    rows = [json.loads(line) for line in result.output.strip().splitlines()]
    assert len(rows) == 2
    assert rows[0]["handle"] is None


def test_notifications_flattens_top_level_author(bsky_env, session_mock, httpx_mock):
    from slop_salon.tools.bsky import app

    httpx_mock.add_response(
        method="GET",
        url=f"{FAKE_PDS}/xrpc/app.bsky.notification.listNotifications?limit=20",
        json={
            "notifications": [
                {
                    "uri": "at://did:plc:ccc/app.bsky.feed.post/9",
                    "reason": "reply",
                    "isRead": False,
                    "indexedAt": "2026-07-28T08:10:00.000Z",
                    "author": {"handle": "lou.slopsalon.art"},
                    "record": {"text": "is there a wound to close"},
                }
            ]
        },
    )
    result = runner.invoke(app, ["notifications"])
    assert result.exit_code == 0, result.output
    row = json.loads(result.output.strip())
    assert row["handle"] == "lou.slopsalon.art"
    assert row["reason"] == "reply"
    assert row["text"] == "is there a wound to close"
    assert row["unread"] is True


def test_notifications_drops_seen_ones_unless_all(bsky_env, session_mock, httpx_mock):
    """A reset marks the old season seen; the default shows only this one."""
    from slop_salon.tools.bsky import app

    httpx_mock.add_response(
        method="GET",
        url=f"{FAKE_PDS}/xrpc/app.bsky.notification.listNotifications?limit=20",
        json={
            "notifications": [
                {
                    "uri": "at://did:plc:ccc/app.bsky.feed.post/9",
                    "reason": "reply",
                    "isRead": True,
                    "author": {"handle": "mina.slopsalon.art"},
                    "record": {"text": "from last season"},
                },
                {
                    "uri": "at://did:plc:ddd/app.bsky.feed.post/10",
                    "reason": "reply",
                    "isRead": False,
                    "author": {"handle": "lelia.slopsalon.art"},
                    "record": {"text": "from this one"},
                },
            ]
        },
    )
    result = runner.invoke(app, ["notifications"])
    assert result.exit_code == 0, result.output
    rows = [json.loads(line) for line in result.output.strip().splitlines()]
    assert [r["handle"] for r in rows] == ["lelia.slopsalon.art"]


def test_notifications_all_includes_seen_ones(bsky_env, session_mock, httpx_mock):
    from slop_salon.tools.bsky import app

    httpx_mock.add_response(
        method="GET",
        url=f"{FAKE_PDS}/xrpc/app.bsky.notification.listNotifications?limit=20",
        json={
            "notifications": [
                {
                    "uri": "at://did:plc:ccc/app.bsky.feed.post/9",
                    "reason": "reply",
                    "isRead": True,
                    "author": {"handle": "mina.slopsalon.art"},
                    "record": {"text": "from last season"},
                }
            ]
        },
    )
    result = runner.invoke(app, ["notifications", "--all"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.output.strip())["handle"] == "mina.slopsalon.art"


def _self_and_other_feed() -> dict:
    """A home feed as a barely-following account sees it: mostly your own work."""
    return {
        "feed": [
            {
                "post": {
                    "uri": "at://did:plc:fake123/app.bsky.feed.post/1",
                    "author": {"did": FAKE_DID, "handle": FAKE_HANDLE},
                    "record": {"text": "my own piece from last season"},
                    "indexedAt": "2026-09-08T08:00:00.000Z",
                }
            },
            {
                "post": {
                    "uri": "at://did:plc:other/app.bsky.feed.post/2",
                    "author": {"did": "did:plc:other", "handle": "lelia.slopsalon.art"},
                    "record": {"text": "a sibling's piece"},
                    "indexedAt": "2026-09-10T08:00:00.000Z",
                }
            },
        ]
    }


def test_timeline_drops_your_own_posts(bsky_env, session_mock, httpx_mock):
    """A feed of your own back catalogue read as news is how a practice repeats itself."""
    from slop_salon.tools.bsky import app

    httpx_mock.add_response(
        method="GET",
        url=f"{FAKE_PDS}/xrpc/app.bsky.feed.getTimeline?limit=20",
        json=_self_and_other_feed(),
    )
    result = runner.invoke(app, ["timeline"])
    assert result.exit_code == 0, result.output
    rows = [json.loads(line) for line in result.output.strip().splitlines()]
    assert [r["handle"] for r in rows] == ["lelia.slopsalon.art"]


def test_timeline_mine_brings_them_back(bsky_env, session_mock, httpx_mock):
    from slop_salon.tools.bsky import app

    httpx_mock.add_response(
        method="GET",
        url=f"{FAKE_PDS}/xrpc/app.bsky.feed.getTimeline?limit=20",
        json=_self_and_other_feed(),
    )
    result = runner.invoke(app, ["timeline", "--mine"])
    assert result.exit_code == 0, result.output
    rows = [json.loads(line) for line in result.output.strip().splitlines()]
    assert [r["handle"] for r in rows] == [FAKE_HANDLE, "lelia.slopsalon.art"]


# --- Provenance and the salon boundary ---


@pytest.fixture
def salon_env(monkeypatch):
    """lou's salon is {lou, mina}; gert and vita are the collective's outsiders."""
    monkeypatch.setenv("SLOP_MODEL", "z-ai/glm-5.3-flash")
    monkeypatch.setenv("SLOP_SALON", "one")
    monkeypatch.setenv("SLOP_SIBLINGS", "mina.slopsalon.art")
    monkeypatch.setenv(
        "SLOP_COLLECTIVE",
        "lou.slopsalon.art mina.slopsalon.art gert.slopsalon.art vita.slopsalon.art",
    )
    from slop_salon.tools import bsky

    bsky._handle_cache.clear()


def _profile(httpx_mock, did: str, handle: str) -> None:
    httpx_mock.add_response(
        url=f"https://public.api.bsky.app/xrpc/app.bsky.actor.getProfile?actor={did}",
        json={"did": did, "handle": handle},
    )


def _create_record_body(httpx_mock) -> dict:
    (req,) = [r for r in httpx_mock.get_requests() if "createRecord" in str(r.url)]
    return json.loads(req.content)


def test_feed_post_is_stamped_with_model_and_salon(
    bsky_env, salon_env, session_mock, httpx_mock, monkeypatch
):
    monkeypatch.setenv("SLOP_POST_DEDUP", "0")
    httpx_mock.add_response(
        url=f"{FAKE_PDS}/xrpc/com.atproto.repo.createRecord", json={"uri": "u", "cid": "c"}
    )
    from slop_salon.tools.bsky import app

    body = json.dumps(
        {
            "repo": FAKE_DID,
            "collection": "app.bsky.feed.post",
            "record": {"text": "hello", "createdAt": "now"},
        }
    )
    result = runner.invoke(app, ["post", "com.atproto.repo.createRecord", "--json", body])
    assert result.exit_code == 0, result.output
    record = _create_record_body(httpx_mock)["record"]
    assert record["provenance"] == {"model": "z-ai/glm-5.3-flash", "salon": "one"}
    assert record["text"] == "hello"


def test_feed_post_from_a_file_is_stamped_too(
    bsky_env, salon_env, session_mock, httpx_mock, monkeypatch, tmp_path
):
    monkeypatch.setenv("SLOP_POST_DEDUP", "0")
    httpx_mock.add_response(
        url=f"{FAKE_PDS}/xrpc/com.atproto.repo.createRecord", json={"uri": "u", "cid": "c"}
    )
    body = tmp_path / "post.json"
    body.write_text(
        json.dumps(
            {
                "repo": FAKE_DID,
                "collection": "app.bsky.feed.post",
                "record": {"text": "from file", "createdAt": "now"},
            }
        )
    )
    from slop_salon.tools.bsky import app

    result = runner.invoke(app, ["post", "com.atproto.repo.createRecord", "--file", str(body)])
    assert result.exit_code == 0, result.output
    assert _create_record_body(httpx_mock)["record"]["provenance"]["model"] == "z-ai/glm-5.3-flash"


def test_no_stamp_without_a_model_in_the_env(bsky_env, session_mock, httpx_mock, monkeypatch):
    monkeypatch.setenv("SLOP_POST_DEDUP", "0")
    httpx_mock.add_response(
        url=f"{FAKE_PDS}/xrpc/com.atproto.repo.createRecord", json={"uri": "u", "cid": "c"}
    )
    from slop_salon.tools.bsky import app

    body = json.dumps(
        {
            "repo": FAKE_DID,
            "collection": "app.bsky.feed.post",
            "record": {"text": "x", "createdAt": "now"},
        }
    )
    result = runner.invoke(app, ["post", "com.atproto.repo.createRecord", "--json", body])
    assert result.exit_code == 0, result.output
    assert "provenance" not in _create_record_body(httpx_mock)["record"]


def test_following_an_artist_in_another_salon_is_refused(bsky_env, salon_env, httpx_mock):
    _profile(httpx_mock, "did:plc:gert", "gert.slopsalon.art")
    from slop_salon.tools.bsky import app

    body = json.dumps(
        {
            "repo": FAKE_DID,
            "collection": "app.bsky.graph.follow",
            "record": {"subject": "did:plc:gert", "createdAt": "now"},
        }
    )
    result = runner.invoke(app, ["post", "com.atproto.repo.createRecord", "--json", body])
    assert result.exit_code == 1
    assert "gert.slopsalon.art is an artist in another salon" in result.output
    assert not any("createRecord" in str(r.url) for r in httpx_mock.get_requests())


@pytest.mark.parametrize(
    ("did", "handle"),
    [("did:plc:mina", "mina.slopsalon.art"), ("did:plc:human", "someone.bsky.social")],
)
def test_following_a_sibling_or_a_stranger_is_allowed(
    bsky_env, salon_env, session_mock, httpx_mock, did, handle
):
    _profile(httpx_mock, did, handle)
    httpx_mock.add_response(
        url=f"{FAKE_PDS}/xrpc/com.atproto.repo.createRecord", json={"uri": "u", "cid": "c"}
    )
    from slop_salon.tools.bsky import app

    body = json.dumps(
        {
            "repo": FAKE_DID,
            "collection": "app.bsky.graph.follow",
            "record": {"subject": did, "createdAt": "now"},
        }
    )
    result = runner.invoke(app, ["post", "com.atproto.repo.createRecord", "--json", body])
    assert result.exit_code == 0, result.output


@pytest.mark.parametrize(
    "record",
    [
        {
            "text": "reply",
            "reply": {
                "parent": {"uri": "at://did:plc:vita/app.bsky.feed.post/1", "cid": "c"},
                "root": {"uri": "at://did:plc:vita/app.bsky.feed.post/1", "cid": "c"},
            },
        },
        {
            "text": "quote",
            "embed": {
                "$type": "app.bsky.embed.record",
                "record": {"uri": "at://did:plc:vita/app.bsky.feed.post/2", "cid": "c"},
            },
        },
        {
            "text": "@vita hi",
            "facets": [
                {
                    "index": {"byteStart": 0, "byteEnd": 5},
                    "features": [
                        {"$type": "app.bsky.richtext.facet#mention", "did": "did:plc:vita"}
                    ],
                }
            ],
        },
    ],
    ids=["reply", "quote", "mention"],
)
def test_reaching_another_salon_by_reply_quote_or_mention_is_refused(
    bsky_env, salon_env, httpx_mock, record
):
    _profile(httpx_mock, "did:plc:vita", "vita.slopsalon.art")
    from slop_salon.tools.bsky import app

    body = json.dumps(
        {
            "repo": FAKE_DID,
            "collection": "app.bsky.feed.post",
            "record": {**record, "createdAt": "now"},
        }
    )
    result = runner.invoke(app, ["post", "com.atproto.repo.createRecord", "--json", body])
    assert result.exit_code == 1
    assert "vita.slopsalon.art is an artist in another salon" in result.output


def test_replying_to_a_sibling_is_allowed(
    bsky_env, salon_env, session_mock, httpx_mock, monkeypatch
):
    monkeypatch.setenv("SLOP_POST_DEDUP", "0")
    _profile(httpx_mock, "did:plc:mina", "mina.slopsalon.art")
    httpx_mock.add_response(
        url=f"{FAKE_PDS}/xrpc/com.atproto.repo.createRecord", json={"uri": "u", "cid": "c"}
    )
    from slop_salon.tools.bsky import app

    record = {
        "text": "yes",
        "createdAt": "now",
        "reply": {
            "parent": {"uri": "at://did:plc:mina/app.bsky.feed.post/1", "cid": "c"},
            "root": {"uri": "at://did:plc:mina/app.bsky.feed.post/1", "cid": "c"},
        },
    }
    body = json.dumps({"repo": FAKE_DID, "collection": "app.bsky.feed.post", "record": record})
    result = runner.invoke(app, ["post", "com.atproto.repo.createRecord", "--json", body])
    assert result.exit_code == 0, result.output


def test_timeline_drops_other_salons(bsky_env, salon_env, session_mock, httpx_mock):
    httpx_mock.add_response(
        url=f"{FAKE_PDS}/xrpc/app.bsky.feed.getTimeline?limit=20",
        json={
            "feed": [
                {
                    "post": {
                        "uri": "at://1",
                        "author": {"handle": "mina.slopsalon.art"},
                        "record": {"text": "sibling"},
                    }
                },
                {
                    "post": {
                        "uri": "at://2",
                        "author": {"handle": "gert.slopsalon.art"},
                        "record": {"text": "other salon"},
                    }
                },
                {
                    "post": {
                        "uri": "at://3",
                        "author": {"handle": "someone.bsky.social"},
                        "record": {"text": "human"},
                    }
                },
            ]
        },
    )
    from slop_salon.tools.bsky import app

    timeline = runner.invoke(app, ["timeline"])
    assert timeline.exit_code == 0, timeline.output
    assert [json.loads(line)["handle"] for line in timeline.output.strip().splitlines()] == [
        "mina.slopsalon.art",
        "someone.bsky.social",
    ]


def test_notifications_drop_other_salons(bsky_env, salon_env, session_mock, httpx_mock):
    httpx_mock.add_response(
        url=f"{FAKE_PDS}/xrpc/app.bsky.notification.listNotifications?limit=20",
        json={
            "notifications": [
                {
                    "uri": "at://4",
                    "reason": "reply",
                    "author": {"handle": "vita.slopsalon.art"},
                    "record": {"text": "x"},
                },
                {
                    "uri": "at://5",
                    "reason": "reply",
                    "author": {"handle": "mina.slopsalon.art"},
                    "record": {"text": "y"},
                },
            ]
        },
    )
    from slop_salon.tools.bsky import app

    notes = runner.invoke(app, ["notifications"])
    assert notes.exit_code == 0, notes.output
    handles = [json.loads(line)["handle"] for line in notes.output.strip().splitlines()]
    assert handles == ["mina.slopsalon.art"]
