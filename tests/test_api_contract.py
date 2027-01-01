def test_review_desk_health(studio):
    data = studio.api("/api/health")
    counts = ["assets", "cast", "materials", "presets", "packs", "queued_jobs"]
    assert set(data) == {*counts, "ok", "service", "version", "port", "active_job"}
    assert data["ok"] is True
    assert (data["service"], data["version"]) == ("veil-studio", "2.3.0")
    assert type(data["port"]) is int and data["port"] == studio.port
    assert all(type(data[k]) is int and data[k] >= 0 for k in counts)
    assert data["active_job"] is None and data["queued_jobs"] == 0
    assert (data["assets"], data["materials"], data["presets"], data["packs"]) == (
        35,
        12,
        7,
        1,
    )


def test_capabilities(studio):
    data = studio.api("/api/capabilities")
    assert data["ok"] is True and isinstance(data["voices"], list)
    for key in [
        "blender",
        "ffmpeg",
        "earshot",
        "acestep",
        "zonos3",
        "elevenlabs",
        "colab",
        "colab_ideogram",
        "colab_previs",
        "sign_rescue",
        "colab_foley",
        "bloodshot",
    ]:
        tool = data["tools"][key]
        assert type(tool["ready"]) is bool and isinstance(tool["detail"], str)


def test_core_manifest(studio):
    m = studio.api("/api/manifest")
    assert type(m["schema_version"]) is int and m["schema_version"] == 1
    assert m["branding"] == {
        "title": "Veil Studio",
        "subtitle": "Modular 3D Soundstage",
    }
    assert len(m["packs"]) == 1
    assert {
        "id": "core",
        "title": "Veil Studio Starter",
        "version": "2.1.0",
        "assets": 35,
        "materials": 12,
    }.items() <= m["packs"][0].items()
    assert m["collections"] and m["voices"]
    for c in m["collections"]:
        assert c["slug"] and c["label"] and type(c["order"]) is int
    assert all(v["id"] and v["label"] for v in m["voices"])
    assert len(m["assets"]) == 35 and len(m["materials"]) == 12
    for a in m["assets"]:
        assert a["pack_id"] == "core" and a["slug"] and a["collection"]
        for key in ("glb", "iso_png"):
            assert a["urls"][key] == "../" + a["files"][key]
    for mat in m["materials"]:
        assert mat["pack_id"] == "core" and mat["folder"] and mat["slug"]
        urls = mat["urls"]
        assert "export_json" in urls
        assert all(
            url.startswith("../materials/")
            for url in (urls["sheet_png"], urls["maps"]["albedo"])
        )
    for kind in ("skyboxes", "backdrops"):
        assert len(m[kind]) >= 6
        for item in m[kind]:
            assert (
                item["title"]
                and item["slug"]
                and item["url"].startswith(f"../assets/{kind}/")
            )
            if kind == "skyboxes":
                assert isinstance(item["strength"], (float, int))
    assert {"office", "empty", "alley", "diner", "precinct", "el_underpass"} <= {
        t["id"]
        for t in m["templates"]
        if t["pack_id"] == "core" and t["title"] and t["group"] and t["scene"]
    }
    stage = m["stage"]
    assert type(stage["blend_ready"]) is bool and "comparison_png" in stage
    assert len(stage["presets"]) == 7
    for p in stage["presets"]:
        assert p["title"] and p["slug"] and isinstance(p["materials"], dict)
        assert p["render_url"] == "../" + p["render_png"]


def test_scene_roundtrip(studio):
    scene = next(
        t["scene"]
        for t in studio.api("/api/manifest")["templates"]
        if t["id"] == "office"
    )
    scene["name"] = "roundtrip"
    saved = studio.api("/api/composer/save", scene)
    assert saved["ok"] is True and saved["scene"]["name"] == "roundtrip"
    assert (studio.workspace / "scenes/roundtrip.json").is_file()
    loaded = studio.api("/api/composer/load?name=roundtrip")
    assert loaded["ok"] is True and loaded["scene"] == saved["scene"]
    assert [i["slug"] for i in loaded["scene"]["items"]] == [
        i["slug"] for i in scene["items"]
    ]


def test_soft_delete(studio):
    path = studio.workspace / "uploads/daily.png"
    content = path.read_bytes()
    files = studio.api("/api/files")
    assert "portraits" in files
    row = next(i for i in files["images"] if i["name"] == path.name)
    result = studio.api("/api/files/delete", {"id": row["id"]})
    assert result["ok"] is True and not path.exists()
    assert (path.parent / ".trash" / result["trashed"]).read_bytes() == content
    assert all(i["id"] != row["id"] for i in studio.api("/api/files")["images"])


def test_empty_json_posts(studio):
    import http.client

    # This fixture launches with an empty PATH and no real Colab controller.
    for route, status in (("jobs/000000000000/cancel", 404), ("colab/stop", 503), ("packs/rescan", 200),
                          ("cam-finish", 400), ("photo-ruler", 400)):
        conn = http.client.HTTPConnection("127.0.0.1", studio.port, timeout=10)
        try:
            conn.request("POST", "/api/" + route, b"", {"Content-Type": "application/json"})
            assert conn.getresponse().status == status
        finally:
            conn.close()


def test_stage_snapshot_and_exports(workspace, monkeypatch):
    import json
    import sys
    from pathlib import Path
    from unittest.mock import Mock
    from stage import swap_stage
    from veil_studio import server
    from tests.conftest import ROOT

    packs = server.PackRegistry(ROOT, config_dir=workspace)
    monkeypatch.setattr(packs, "stage_input", lambda: None)
    monkeypatch.setattr(server, "CACHE_DIR", workspace)
    monkeypatch.setattr(server, "PREVIS_DIR", workspace)
    required = []

    def record_tool(name, settings, providers):
        required.append(name)
        return {"ready": True}

    monkeypatch.setattr(server, "tool_status", record_tool)
    handler = Mock()
    handler.server.packs = packs
    jobs = handler.server.jobs
    jobs.registry.packs = packs
    jobs.preflight = lambda kind, argv: server.preflight(kind, argv, None, None)
    slug = packs.get_manifest()["materials"][0]["slug"]
    server.StudioHandler._handle_stage_render(handler, {"overrides": {"floor_main": slug}})
    argv = jobs.submit.call_args.kwargs["argv"]
    assert "--factory-startup" in argv
    scene = json.loads(Path(argv[argv.index("--scene") + 1]).read_text())
    assert scene["shell"]["materials"]["floor_main"] == slug
    monkeypatch.setattr(sys, "argv", ["blender", "--", "--scene", argv[argv.index("--scene") + 1]])
    monkeypatch.setattr(swap_stage, "RESOLVED_MATERIALS", {})
    for name in ("open_stage", "use_open_pack", "apply_preset"):
        monkeypatch.setattr(swap_stage, name, Mock())
    swap_stage.main()
    swap_stage.apply_preset.assert_called_once_with("office", overrides={"floor_main": slug})
    assert swap_stage.patina_maps(slug)[0]["albedo"].is_file()

    server.StudioHandler._handle_previs_export(handler, {})
    queued = jobs.submit.call_args.kwargs
    assert queued["then"][1:3] == ["export-previs", str(swap_stage.STAGE_BLEND)]
    assert str(swap_stage.STAGE_BLEND) in queued["argv"]
    assert required == ["blender", "blender", "colab_previs"]

    required.clear()
    template = packs.get_manifest()["templates"][0]["scene"]
    server.composer_job("blend", {"scene": dict(template, name="test")}, jobs, handler.server.settings)
    assert required == ["blender"]
    assert jobs.submit.call_args.kwargs["then"] is None
    assert "--save-blend" in jobs.submit.call_args.kwargs["argv"]
    server.composer_job("export", {"scene": dict(template, name="test")}, jobs, handler.server.settings)
    assert required[-2:] == ["blender", "colab_previs"]
    assert jobs.submit.call_args.kwargs["then"][1] == "export-previs"


def test_live_settings_and_providers(studio):
    snapshot = studio.api("/api/settings")
    assert snapshot["ok"] and "blender" in snapshot["tool_probes"]
    assert snapshot["settings"]["workspace"]["show_colab_strip"] == "auto"
    providers = studio.api("/api/providers")
    assert providers["ok"] and providers["defaults"] == snapshot["settings"]["defaults"]
    assert providers["colab_strip_visible"] is False
    assert isinstance(providers["webhook_templates"], list)
    assert {"google_gemini", "local_free", "runpod", "elevenlabs", "comfyui", "colab_cli"} <= {
        item["id"] for item in providers["providers"]
    }
    for preference, visible in (("always", True), ("never", False), ("auto", False)):
        saved = studio.api("/api/settings", {"workspace": {"show_colab_strip": preference}})
        assert saved["ok"] and saved["providers"] and "secrets" in saved
        assert saved["settings"]["workspace"]["show_colab_strip"] == preference
        assert studio.api("/api/providers")["colab_strip_visible"] is visible
    studio.api("/api/settings", {"workspace": {"show_colab_strip": "sometimes"}}, status=400)
    studio.api("/api/providers/test", {"provider": "absent"}, status=400)


def test_provider_errors(studio):
    job = {"provider": "google_gemini", "job_type": "video", "mode": "animate"}
    for patch in ({"inputs": []}, {"options": False}, {"job_type": "unknown"}, {"provider": "missing"}):
        assert not studio.api("/api/jobs/execute", {**job, **patch}, status=400)["ok"]
    assert not studio.api("/api/jobs/execute", job, status=503)["ok"]


def test_provider_dispatch(monkeypatch, tmp_path):
    from unittest.mock import Mock
    from veil_studio import server

    handler = object.__new__(server.StudioHandler)
    handler.server = Mock()
    handler.server.settings.secrets.redact.side_effect = lambda text: text
    handler._send_json = Mock()
    registry = handler.server.providers
    provider = registry.resolve.return_value = registry.get.return_value
    provider.info.id = "example"
    provider.info.lane = "cloud_api"
    provider.lane_for.return_value = "local_blender"
    provider.info.modes = {"image": ("generate",)}
    provider.check_ready.return_value = {"ready": True}
    provider.validate_params.return_value = {"validated": True}
    monkeypatch.setattr(server.projects, "path", lambda folder: tmp_path)
    for path, payload, status in (
        ("/api/jobs/execute", {"job_type": "image", "mode": "generate",
                                "inputs": {"prompt": "sky"}, "options": {"steps": 4}}, 200),
        ("/api/pipeline/generate", {"prompt": "sky", "provider_options": {"steps": 4}}, 202),
    ):
        handler._post(path, {**payload, "provider": "example"})
        assert handler._send_json.call_args.args[0] == status
        registry.resolve.assert_called_with("image", "example", "generate")
        provider.validate_params.assert_called_with(
            "image", "generate", {"prompt": "sky", "steps": 4}, handler.server.registry)
        queued = handler.server.jobs.submit.call_args.kwargs
        provider.lane_for.assert_called_with("image", "generate")
        assert queued["output_dir"] == tmp_path and queued["lane"] == "local_blender"
        ctx = object()
        queued["runner"](ctx)
        provider.execute.assert_called_with("image", "generate", {"validated": True}, ctx)

    handler.server.jobs.submit.reset_mock()
    handler.path = "/api/jobs/execute"
    handler.headers = Mock()
    handler.headers.__contains__ = Mock(return_value=False)
    handler.headers.get_content_type.return_value = "application/json"
    handler._read_json = Mock(return_value={"job_type": "image", "mode": "generate", "provider": "example"})
    provider.validate_params.side_effect = ValueError("invalid prompt")
    handler._route(True)
    assert handler._send_json.call_args.args[0] == 400
    handler.server.jobs.submit.assert_not_called()


def test_video_interaction_sidecar(studio):
    import json

    outputs = studio.workspace / "outputs"
    for name, value in (("take", "abc:01.X_-"), ("bad", "a/b"), ("long", "x" * 129), ("link", None)):
        (outputs / f"{name}.mp4").write_bytes(b"video")
        sidecar = outputs / f"{name}.meta.json"
        if value is None:
            sidecar.symlink_to(outputs / "take.meta.json")
        else:
            sidecar.write_text(json.dumps({"interaction_id": value, "extra": "private-field"}))
    videos = studio.api("/api/files")["videos"]
    assert "private-field" not in json.dumps(videos)
    assert {v["name"]: v.get("interaction_id") for v in videos} == {
        "take.mp4": "abc:01.X_-", "bad.mp4": None, "long.mp4": None, "link.mp4": None,
    }


def test_settings_reject_inline_credentials(studio):
    canary = "synthetic-credential-736"
    studio.api("/api/settings/secrets", {"key": "custom:demo", "value": canary})
    row = {"id": "demo", "jobs": ["video"], "submit_url": "https://example.test",
           "payload_template": {"nested": [{"value": "prefix-" + canary}]}}
    for patch in ({"tools": {"ffmpeg": "/bin/" + canary}},
                  {"providers": {"custom_http": [row]}},
                  {"services": {"mirli_url": "https://user:pass@example.test"}},
                  {"services": {"mirli_url": "https://example.test/?api%5Fkey=x"}}):
        result = studio.api("/api/settings", patch, status=400)
        assert not result["ok"] and canary not in str(result)
    assert canary not in str(studio.api("/api/settings"))


def test_embedded_credentials_never_reach_settings(studio, tmp_path):
    import json

    studio.api("/api/settings", {"workspace": {"show_colab_strip": "auto"}})
    path = tmp_path / "config" / "settings.json"
    original = path.read_bytes()
    patches = [{"services": {"mirli_url": f"https://example.test/?{name}=inline-canary"}}
               for name in ("apiKey", "client_secret", "refresh_token")]
    for value in (" https://user:inline-canary@example.test", "call https://example.test?token=inline-canary"):
        row = {"id": "demo", "jobs": ["video"], "submit_url": "https://example.test",
               "payload_template": {"nested": [{"value": value}]}}
        patches.append({"providers": {"custom_http": [row]}})
    for patch in patches:
        assert not studio.api("/api/settings", patch, status=400)["ok"]
        assert path.read_bytes() == original
        assert "inline-canary" not in str(studio.api("/api/settings"))
        # A legacy file with the same credentials must also fail closed.
        try:
            path.write_text(json.dumps(patch))
            result = studio.api("/api/settings", status=400)
            assert not result["ok"] and "inline-canary" not in str(result)
        finally:
            path.write_bytes(original)
