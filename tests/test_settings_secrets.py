import io
import json
import os
import socket
import stat
from types import SimpleNamespace

import pytest

from veil_studio import net_guard as net
from veil_studio.settings import KNOWN_SECRET_KEYS, SettingsStore


@pytest.fixture
def settings(tmp_path, monkeypatch):
    for key in (*KNOWN_SECRET_KEYS, "GOOGLE_API_KEY", "VEIL_STUDIO_ENV_FILE"):
        monkeypatch.delenv(key, raising=False)
    return SettingsStore(tmp_path / "cfg", studio_root=tmp_path)


def test_precedence_and_status(settings, tmp_path, monkeypatch):
    key = "GEMINI_API_KEY"
    store = settings.secrets
    assert store.status_map()[key] == dict(configured=False, source="none", updated_at=None)
    (tmp_path / ".env").write_text("export GOOGLE_API_KEY='file-value'\n")
    assert store.get(key) == "file-value"
    assert store.status_map()[key]["source"] == "env_file"
    monkeypatch.setenv("GOOGLE_API_KEY", "alias-value")
    assert store.get(key) == "alias-value"
    monkeypatch.setenv(key, "direct-value")
    assert store.get(key) == "direct-value"
    result = store.set(key, "saved-value")
    assert store.get(key) == "saved-value"
    assert result == dict(configured=True, source="secrets_file", updated_at=result["updated_at"])
    assert isinstance(result["updated_at"], int)
    store.set("plugin:sample:auth", "private-value")
    public = settings.public_snapshot(["custom:example"])
    assert "value" not in json.dumps(public)
    for item in public["secrets"].values():
        assert set(item) == {"configured", "source", "updated_at"}
    assert store.clear(key) == dict(configured=True, source="env", updated_at=None)
    assert store.get(key) == "direct-value"


@pytest.mark.parametrize("key", ["unknown", "custom:", "custom:../x", "plugin:a:b:c", "custom:X", "custom:"+"a"*65])
def test_key_validation(settings, key):
    for call in (settings.secrets.get, settings.secrets.clear, lambda k: settings.secrets.set(k, "test")):
        with pytest.raises(ValueError):
            call(key)


@pytest.mark.skipif(os.name != "posix", reason="POSIX permissions")
def test_modes_and_repair(settings):
    settings.secrets.set("custom:test", "test-secret")
    settings.update({})
    assert stat.S_IMODE(settings.config_dir.stat().st_mode) == 0o700
    for path in (settings.path, settings.secrets.path):
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        path.chmod(0o644)
        settings.public_snapshot()
        assert stat.S_IMODE(path.stat().st_mode) == 0o600


@pytest.mark.parametrize("target", ["folder", "settings", "secrets"])
def test_symlinks(settings, tmp_path, target):
    outside = tmp_path / "outside"
    folder = settings.config_dir
    if target == "folder":
        outside.mkdir()
        folder.symlink_to(outside)
    else:
        folder.mkdir()
        outside.write_text("{}")
        (folder / (target + ".json")).symlink_to(outside)
    calls = []
    if target != "secrets":
        calls.extend([settings.get_all, lambda: settings.update({})])
    if target != "settings":
        calls.extend([settings.secrets.status_map, lambda: settings.secrets.set("custom:t", "test")])
    for call in calls:
        with pytest.raises(ValueError):
            call()
    assert not list(outside.iterdir()) if outside.is_dir() else outside.read_text() == "{}"


@pytest.mark.parametrize("text", ["Bearer abc", "Key abc_123456789012", "xi-api-key: abc",
                                  '"x-goog-api-key": "abc"', "?key=abc&x=1", "long-abc-token"])
def test_redaction(settings, text):
    settings.secrets.set("custom:t", "long-abc-token")
    clean = settings.secrets.redact(text)
    assert "abc" not in clean and "[REDACTED]" in clean


@pytest.mark.parametrize("patch", [
    {"tools": {"ffmpeg": "a\0b"}}, {"tools": {"blender": "a\nb"}},
    {"services": {"mirli_url": "file:///tmp"}}, {"services": {"zonos3_url": "http://user:pass@local"}},
    {"services": {"acestep_url": "http://169.254.169.254"}},
    {"workspace": {"default_cycles_samples": 0}}, {"workspace": {"default_cycles_samples": 513}},
    {"workspace": {"default_cycles_samples": True}}, {"workspace": {"show_colab_strip": "yes"}},
    {"providers": {"runpod": {"api_key": "no"}}},
])
def test_invalid_patch(settings, patch):
    with pytest.raises(ValueError):
        settings.update(patch)
    assert not settings.path.exists()


def test_live_config(settings, monkeypatch, tmp_path):
    from veil_studio import config, cli
    env = tmp_path / "env"
    env.write_text("GOOGLE_API_KEY=example-value\n")
    for name in ("VEIL_STUDIO_CONFIG_DIR", "VEIL_STUDIO_ENV_FILE", "VEIL_STUDIO_FFMPEG"):
        monkeypatch.setenv(name, "")
    store = cli.configure(SimpleNamespace(env_file=env, config_dir=settings.config_dir, workspace=None))
    assert store.secrets.status_map()["GEMINI_API_KEY"]["source"] == "env_file"
    monkeypatch.setenv("VEIL_STUDIO_FFMPEG", "/bin/test")
    assert config.get_tool_path("ffmpeg") == "/bin/test"
    store.update({"tools": {"ffmpeg": "/custom/bin"}, "workspace": {"default_cycles_samples": 512}})
    store.update({"services": {"mirli_url": "http://localhost:8080/"}})
    assert store.revision == 2
    assert config.get_tool_path("ffmpeg") == "/custom/bin"
    assert config.get_service_url("mirli") == "http://localhost:8080"
    assert store.get_all()["workspace"]["default_cycles_samples"] == 512


def test_custom(settings):
    row = dict(id="sample", jobs=["video"], modes=["animate"], submit_url="https://sample.test")
    settings.update({"providers": {"custom_http": [row]}})
    for patch in (dict(id="../"), dict(jobs=["bad"]), dict(modes=["generate"]),
                  dict(health_url="http://10.0.0.1"), dict(submit_url="file:///a"),
                  dict(auth={"secret_key": "GEMINI_API_KEY"})):
        with pytest.raises(ValueError):
            settings.update({"providers": {"custom_http": [row | patch]}})
    assert settings.get_provider_config("http:sample") == row


@pytest.fixture
def wire(monkeypatch):
    calls, replies = [], []

    def resolve(host, port, **kwargs):
        address = {"127.0.0.1": "127.0.0.1", "::1": "::1", "local.test": "127.0.0.1", "localhost": "::1", "internal.test": "10.1.1.2",
                   "metadata.test": "169.254.169.254"}.get(host, "8.8.8.8")
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, port))]

    def respond(self, factory, req, **kwargs):
        calls.append(req)
        code, headers, data = replies.pop(0)
        result = io.BytesIO(data)
        result.code = result.status = code
        result.msg = "test"
        result.info = lambda: headers
        result.headers = headers
        return result

    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    monkeypatch.setattr(net._Transport, "do_open", respond)
    return calls, replies


@pytest.mark.parametrize("host", ["169.254.169.254", "[fe80::1]", "[::]", "0.1.2.3", "224.0.0.1",
                                  "[ff02::1]", "[::ffff:169.254.169.254]", "metadata.test"])
def test_unconditional_blocks(wire, host):
    with pytest.raises(net.NetworkPolicyError):
        net.validate_outbound_url("https://" + host, allow_private_network=True)


@pytest.mark.parametrize("url", ["https://10.0.0.1", "https://internal.test", "https://local.test",
                                 "http://public.test", "file:///tmp", "gopher://test", "ftp://test", "data://test"])
def test_default_blocks(wire, url):
    with pytest.raises(net.NetworkPolicyError):
        net.validate_outbound_url(url)


def test_private_and_loopback(wire):
    assert net.validate_outbound_url("http://localhost")
    assert net.validate_outbound_url("http://internal.test", allow_private_network=True)


@pytest.mark.parametrize("private", [False, True])
@pytest.mark.parametrize("target", ["http://127.0.0.1", "http://localhost", "http://[::1]", "https://internal.test"])
def test_public_redirect_to_private_blocked(wire, target, private):
    calls, replies = wire
    replies.append((302, {"Location": target}, b""))
    with pytest.raises(net.NetworkPolicyError):
        net.safe_http_request("https://provider.test", allow_private_network=private)
    assert len(calls) == 1


def test_key_redaction_preserves_instructions(settings):
    redact = settings.secrets.redact
    message = "Add a Gemini API key in Settings"
    assert redact(message) == message
    assert redact("Key in Settings") == "Key in Settings"
    assert redact("Authorization: Key secret_tok_1234567890") == "Authorization: [REDACTED]"


def test_redirects(wire):
    calls, replies = wire
    replies.extend([(302, {"Location": "https://cdn.test/path"}, b""), (200, {}, b"ok")])
    assert net.safe_http_request("https://provider.test", unredirected_headers={"Authorization": "test"})[2] == b"ok"
    assert calls[0].get_header("Authorization") and not calls[1].has_header("Authorization")
    for host in ("metadata.test", "internal.test"):
        replies.append((302, {"Location": "https://" + host}, b""))
        with pytest.raises(net.NetworkPolicyError):
            net.safe_http_request("https://provider.test")
    replies.extend([(302, {"Location": "/again"}, b"")] * 6)
    with pytest.raises(net.NetworkPolicyError, match="redirects"):
        net.safe_http_request("https://provider.test")


def test_bounded_download(wire, tmp_path):
    _, replies = wire
    path = tmp_path / "image.png"
    path.write_bytes(b"old")
    url = "https://cdn.test"
    replies.extend([(200, {}, b"x" * 65537)] * 2 + [(200, {}, b"html")])
    with pytest.raises(net.NetworkPolicyError):
        net.safe_http_request(url, max_bytes=65536)
    for _ in range(2):
        with pytest.raises(net.NetworkPolicyError):
            net.safe_download_media(url, path, max_bytes=65536)
        assert path.read_bytes() == b"old" and list(tmp_path.iterdir()) == [path]


@pytest.mark.parametrize("kind,data", [("jpeg", b"\xff\xd8\xff"), ("png", b"\x89PNG\r\n\x1a\n"),
    ("webp", b"RIFF1234WEBP"), ("wav", b"RIFF1234WAVE"), ("mp4", b"1234ftyp"),
    ("webm", b"\x1aE\xdf\xa3"), ("ogg", b"OggS"), ("mp3", b"ID3")])
def test_magic(wire, tmp_path, kind, data):
    wire[1].append((200, {}, data))
    path = net.safe_download_media("https://cdn.test", tmp_path / "out", allowed_kinds=[kind])
    assert path.read_bytes() == data


def test_connection_uses_checked_address(monkeypatch):
    from unittest.mock import Mock

    lookup = Mock(return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 8001))])
    sock = Mock()
    sock.makefile.return_value = io.BytesIO(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok")
    monkeypatch.setattr(socket, "getaddrinfo", lookup)
    monkeypatch.setattr(socket, "socket", Mock(return_value=sock))
    assert net.safe_http_request("http://localhost:8001/")[2] == b"ok"
    lookup.assert_called_once()
    sock.connect.assert_called_once_with(("127.0.0.1", 8001))


def test_redirect_allowlist_and_error_limit(wire):
    calls, replies = wire
    replies.extend([(302, {"Location": "https://other.test"}, b""), (400, {}, b"error")])
    with pytest.raises(net.NetworkPolicyError):
        net.safe_http_request("https://api.test", allowed_hosts=["api.test"])
    assert len(calls) == 1
    with pytest.raises(net.NetworkPolicyError):
        net.safe_http_request("https://api.test", max_bytes=3)


def test_replace_failure_preserves_previous(settings, monkeypatch):
    settings.secrets.set("custom:test", "original-test")
    def fail(*args, **kwargs):
        raise OSError("simulated failure")
    monkeypatch.setattr(os, "replace", fail)
    with pytest.raises(OSError):
        settings.secrets.set("custom:test", "replacement-test")
    assert settings.secrets.get("custom:test") == "original-test"
    assert list(settings.config_dir.iterdir()) == [settings.secrets.path]


def test_local_defaults_and_colab_tool(settings, monkeypatch):
    for name, port in {"acestep": 8085, "zonos3": 1919, "voicestudio": 3900,
                       "comfyui": 8188, "mirli": 17494}.items():
        monkeypatch.delenv(f"VEIL_STUDIO_{name.upper()}_URL", raising=False)
        assert settings.get_service_url(name) == f"http://127.0.0.1:{port}"
    assert settings.get_provider_config("google_gemini")["image_model"] == "gemini-nano-banana-3"
    monkeypatch.delenv("VEIL_STUDIO_COLAB", raising=False)
    monkeypatch.setenv("VEIL_STUDIO_COLAB_CTL", "/tools/control.py")
    monkeypatch.setattr("veil_studio.settings.shutil.which", lambda name: None)
    assert settings.get_tool_path("colab") is None


@pytest.mark.parametrize("secret", ["Q", "Q7z", "Q7z0foo"])
def test_short_secrets(settings, secret):
    settings.secrets.set("custom:short", secret)
    assert settings.secrets.redact("echo " + secret) == "echo [REDACTED]"


@pytest.mark.parametrize("header", ["Authorization: Basic YWJjOmRlZg==", "X-API-Key: sample", "api-key: sample"])
def test_header_redaction(settings, header):
    assert header.split()[-1] not in settings.secrets.redact(header)


@pytest.mark.parametrize("name", ["api-key", "api%5Fkey", "key", "TOKEN", "secret", "auth", "password",
                                  "credential", "sig", "access_token"])
def test_credential_query_names(settings, name):
    with pytest.raises(ValueError):
        settings.update({"services": {"mirli_url": f"https://example.test/?page=1&{name}=x"}})
    assert not settings.path.exists()


@pytest.mark.parametrize("target", ["fd00:ec2::254", "100.100.100.200", "169.254.1.2", "fe80::1"])
def test_metadata_private_opt_in(monkeypatch, target):
    host = f"[{target}]" if ":" in target else target
    with pytest.raises(net.NetworkPolicyError):
        net.check_url("https://" + host, private=True)
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **kw: [(0, 0, 0, "", (target, 443))])
    with pytest.raises(net.NetworkPolicyError):
        net.validate_outbound_url("https://alias.test", allow_private_network=True)


def test_metadata_hostname_blocked():
    with pytest.raises(net.NetworkPolicyError):
        net.check_url("http://Metadata.Google.Internal.", private=True)


def test_snapshot_blocks_newly_recognized_secret(settings):
    canary = "legacy-test-credential"
    settings.update({"tools": {"ffmpeg": "/tools/" + canary}})
    settings.secrets.set("custom:demo", canary)
    with pytest.raises(ValueError, match="credentials"):
        settings.public_snapshot()
    settings.update({"tools": {"ffmpeg": "/tools/safe"}})


@pytest.mark.parametrize("header", ["X-API-Key", "xi-api-key", "x-goog-api-key", "api-key",
                                    "Authorization: Bearer", "Authorization: Basic",
                                    "Authorization: Key", "Authorization: Token"])
def test_header_punctuation(settings, header):
    prefix = header + (" " if ":" in header else ": ")
    text = prefix + "start&hidden=foo;+/._-==\r\nNext: visible"
    clean = settings.secrets.redact(text)
    assert clean.endswith("[REDACTED]\r\nNext: visible")
    assert "start" not in clean and "hidden" not in clean


@pytest.mark.parametrize("name", ["key", "api-key", "x-api-key", "accessToken", "api%255Fkey"])
def test_query_redaction_preserves_next_parameter(settings, name):
    assert settings.secrets.redact(f"?{name}=abc&next=yes") == "[REDACTED]&next=yes"


@pytest.mark.parametrize("name", ["apiKey", "api%255Fkey", "%252574oken", "clientSecret", "refreshToken",
                                  "accessToken", "passwd", "authorization", "x-api-key", "x-goog-api-key",
                                  "xi-api-key", "signature", "myPassword", "custom_credential"])
def test_normalized_query_credentials(settings, name):
    with pytest.raises(ValueError):
        settings.update({"services": {"mirli_url": f"https://example.test/?{name}=x"}})


def test_quoted_header_fields_preserve_neighbors(settings):
    redact = settings.secrets.redact
    data = {"x-api-key": "first'\"}]&suffix", "visible": "keep",
            "Authorization": 'Digest realm="test", response="hidden"'}
    assert json.loads(redact(json.dumps(data))) == {
        "x-api-key": "[REDACTED]", "visible": "keep", "Authorization": "[REDACTED]"}
    assert redact(r"{'authorization': 'one\'two]}suffix', 'visible': 'keep'}") == (
        "{'authorization': '[REDACTED]', 'visible': 'keep'}")
    assert redact("Gemini API key in Settings") == "Gemini API key in Settings"
