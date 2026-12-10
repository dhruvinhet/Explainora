import httpx

from supabase_store import SupabaseStore


def test_safe_executes_callback_when_client_exists():
    store = SupabaseStore()
    store.client = object()

    assert store._safe("test operation", lambda: "persisted") == "persisted"


def test_safe_contains_persistence_failures():
    store = SupabaseStore()
    store.client = object()

    assert store._safe("test operation", lambda: 1 / 0, default="fallback") == "fallback"


def test_safe_skips_callback_without_client():
    store = SupabaseStore()
    store.enabled = False
    store.client = None
    called = False

    def callback():
        nonlocal called
        called = True

    assert store._safe("test operation", callback, default="offline") == "offline"
    assert called is False


def test_authenticate_validates_bearer_token_with_auth_server(monkeypatch):
    store = SupabaseStore()
    store.enabled = True
    store.url = "https://example.supabase.co"
    store.secret_key = "server-key"

    class Response:
        status_code = 200

        @staticmethod
        def raise_for_status():
            return None

        @staticmethod
        def json():
            return {"id": "user-id"}

    def fake_get(url, *, headers, timeout):
        assert url == "https://example.supabase.co/auth/v1/user"
        assert headers == {"apikey": "server-key", "Authorization": "Bearer access-token"}
        assert timeout == 10.0
        return Response()

    monkeypatch.setattr(httpx, "get", fake_get)
    assert store.authenticate("Bearer access-token") == ("user-id", None)


def test_reauthenticate_password_verifies_the_same_user(monkeypatch):
    store = SupabaseStore()
    store.enabled = True
    store.url = "https://example.supabase.co"
    store.secret_key = "server-key"

    class Response:
        status_code = 200

        @staticmethod
        def raise_for_status():
            return None

        @staticmethod
        def json():
            return {"user": {"id": "user-id"}, "access_token": "temporary-token"}

    def fake_post(url, **kwargs):
        if url.endswith("/logout"):
            assert kwargs["headers"]["Authorization"] == "Bearer temporary-token"
            return Response()
        assert url == "https://example.supabase.co/auth/v1/token"
        assert kwargs["params"] == {"grant_type": "password"}
        assert kwargs["headers"]["apikey"] == "server-key"
        assert kwargs["json"] == {"email": "user@example.com", "password": "secret"}
        assert kwargs["timeout"] == 10.0
        return Response()

    monkeypatch.setattr(httpx, "post", fake_post)
    assert store.reauthenticate_password("user-id", "user@example.com", "secret") == (True, None)


def test_storage_cleanup_recursively_lists_only_objects():
    store = SupabaseStore()
    store.enabled = True

    class Storage:
        def list(self, path, _options):
            return {
                "user-id": [{"name": "videos", "id": None, "metadata": None}, {"name": "avatar.png", "id": "1"}],
                "user-id/videos": [{"name": "final.mp4", "id": "2"}],
            }.get(path, [])

    class StorageRoot:
        @staticmethod
        def from_(_bucket):
            return Storage()

    class Client:
        storage = StorageRoot()

    store.client = Client()
    assert set(store._storage_paths_below("video-assets", "user-id")) == {
        "user-id/avatar.png", "user-id/videos/final.mp4",
    }


def test_delete_account_locks_generation_before_storage_and_auth_cleanup(monkeypatch):
    store = SupabaseStore()
    store.enabled = True
    calls = []

    class Result:
        data = True

    class Call:
        @staticmethod
        def execute():
            calls.append("locked")
            return Result()

    class Bucket:
        @staticmethod
        def remove(paths):
            calls.append(("remove", paths))

    class Storage:
        @staticmethod
        def from_(bucket):
            calls.append(("bucket", bucket))
            return Bucket()

    class Admin:
        @staticmethod
        def delete_user(user_id, should_soft_delete):
            calls.append(("delete_user", user_id, should_soft_delete))

    class Auth:
        admin = Admin()

    class Client:
        storage = Storage()
        auth = Auth()

        @staticmethod
        def rpc(name, params):
            assert name == "prepare_account_deletion"
            assert params == {"p_user_id": "user-id"}
            return Call()

    store.client = Client()
    monkeypatch.setattr(store, "account_job_ids", lambda _user_id: ["abcdef123456"])
    monkeypatch.setattr(store, "_storage_paths_below", lambda bucket, _prefix: [f"user-id/{bucket}.bin"])
    assert store.delete_account("user-id") == ["abcdef123456"]
    assert calls[0] == "locked"
    assert calls[-1] == ("delete_user", "user-id", False)


def test_authenticate_rejects_expired_session(monkeypatch):
    store = SupabaseStore()
    store.enabled = True
    store.url = "https://example.supabase.co"
    store.secret_key = "server-key"

    class Response:
        status_code = 401

    monkeypatch.setattr(httpx, "get", lambda *args, **kwargs: Response())
    assert store.authenticate("Bearer expired") == (None, "Invalid or expired session")


def test_create_job_uses_atomic_quota_rpc():
    store = SupabaseStore()
    store.enabled = True

    class Response:
        data = {"allowed": True, "used": 5, "limit": 5, "remaining": 0}

    class Call:
        @staticmethod
        def execute():
            return Response()

    class Client:
        @staticmethod
        def rpc(name, params):
            assert name == "create_video_job_with_quota"
            assert params["p_user_id"] == "user-id"
            assert params["p_job_id"] == "abcdef123456"
            assert params["p_prompt"] == "Explain gravity"
            assert "source_text" not in params["p_request_payload"]
            return Call()

    store.client = Client()
    result = store.create_job("user-id", "abcdef123456", {
        "prompt": "Explain gravity",
        "duration_seconds": 60,
        "source_text": "private extracted document text",
    })
    assert result == {"allowed": True, "used": 5, "limit": 5, "remaining": 0}


def test_create_job_fails_closed_when_quota_rpc_is_unavailable():
    store = SupabaseStore()
    store.enabled = True

    class Client:
        @staticmethod
        def rpc(_name, _params):
            raise RuntimeError("RPC missing")

    store.client = Client()
    result = store.create_job("user-id", "abcdef123456", {
        "prompt": "Explain gravity",
        "duration_seconds": 60,
    })
    assert result["allowed"] is False
    assert "quota" in result["error"].lower()


def test_cancel_job_uses_owned_atomic_rpc():
    store = SupabaseStore()
    store.enabled = True

    class Response:
        data = {"outcome": "canceled", "status": "canceled"}

    class Call:
        @staticmethod
        def execute():
            return Response()

    class Client:
        @staticmethod
        def rpc(name, params):
            assert name == "cancel_video_job"
            assert params == {"p_user_id": "user-id", "p_job_id": "abcdef123456"}
            return Call()

    store.client = Client()
    assert store.cancel_job("user-id", "abcdef123456") == {
        "outcome": "canceled", "status": "canceled",
    }


def test_worker_can_read_authoritative_cancellation_state():
    store = SupabaseStore()
    store.enabled = True

    class Response:
        data = {"status": "canceled"}

    class Query:
        def select(self, columns):
            assert columns == "status"
            return self

        def eq(self, column, value):
            assert (column, value) == ("id", "abcdef123456")
            return self

        def maybe_single(self):
            return self

        @staticmethod
        def execute():
            return Response()

    class Client:
        @staticmethod
        def table(name):
            assert name == "video_jobs"
            return Query()

    store.client = Client()
    assert store.is_job_canceled("abcdef123456") is True


def test_owned_job_ids_fetches_user_jobs_in_one_query(monkeypatch):
    store = SupabaseStore()
    store.enabled = True
    store.url = "https://example.supabase.co"
    store.secret_key = "server-key"

    class Response:
        @staticmethod
        def raise_for_status():
            return None

        @staticmethod
        def json():
            return [{"id": "aaaaaaaaaaaa"}, {"id": "bbbbbbbbbbbb"}]

    def fake_get(url, *, headers, params, timeout):
        assert url == "https://example.supabase.co/rest/v1/video_jobs"
        assert headers == {"apikey": "server-key", "Authorization": "Bearer server-key"}
        assert params == {"select": "id", "user_id": "eq.user-id"}
        assert timeout == 10.0
        return Response()

    monkeypatch.setattr(httpx, "get", fake_get)
    assert store.owned_job_ids("user-id") == {"aaaaaaaaaaaa", "bbbbbbbbbbbb"}


def test_owned_job_ids_allows_all_jobs_in_local_mode():
    store = SupabaseStore()
    store.enabled = False
    assert store.owned_job_ids(None) is None


def test_authorized_job_ids_uses_user_token_and_rls(monkeypatch):
    store = SupabaseStore()
    store.enabled = True
    store.url = "https://example.supabase.co"
    store.secret_key = "server-key"

    class Response:
        status_code = 200

        @staticmethod
        def raise_for_status():
            return None

        @staticmethod
        def json():
            return [{"id": "aaaaaaaaaaaa"}]

    def fake_get(url, *, headers, params, timeout):
        assert url == "https://example.supabase.co/rest/v1/video_jobs"
        assert headers == {"apikey": "server-key", "Authorization": "Bearer user-token"}
        assert params == {"select": "id"}
        assert timeout == 10.0
        return Response()

    monkeypatch.setattr(httpx, "get", fake_get)
    assert store.authorized_job_ids("Bearer user-token") == ({"aaaaaaaaaaaa"}, None, 200)


def test_authorized_job_ids_rejects_missing_token():
    store = SupabaseStore()
    store.enabled = True
    assert store.authorized_job_ids("") == (set(), "Authentication required", 401)


class _Recorder:
    """Minimal fake of the Supabase client: records table writes, RPCs and storage calls."""

    def __init__(self, rows=None):
        self.calls = []
        self.rows = rows or {}

    def table(self, name):
        recorder = self

        class Query:
            def __init__(self):
                self.op, self.payload, self.filters = None, None, []

            def select(self, columns):
                self.op = "select"
                return self

            def update(self, payload):
                self.op, self.payload = "update", payload
                return self

            def eq(self, column, value):
                self.filters.append((column, value))
                return self

            def maybe_single(self):
                return self

            def execute(self):
                recorder.calls.append((name, self.op, self.payload, tuple(self.filters)))
                data = recorder.rows.get(name) if self.op == "select" else [{"id": "x"}]

                class Result:
                    pass

                result = Result()
                result.data = data
                return result

        return Query()

    def rpc(self, name, params):
        recorder = self

        class Call:
            def execute(self):
                recorder.calls.append(("rpc", name, params))

                class Result:
                    data = True

                return Result()

        return Call()

    @property
    def storage(self):
        recorder = self

        class Bucket:
            def upload(self, path, file, file_options):
                recorder.calls.append(("upload", path))

            def remove(self, paths):
                recorder.calls.append(("remove", tuple(paths)))

        class Storage:
            def from_(self, bucket):
                return Bucket()

        return Storage()


def test_redo_publishes_versioned_media_and_removes_the_old_files(tmp_path, monkeypatch):
    out, work = tmp_path / "out" / "vid", tmp_path / "work" / "vid"
    (work / "segments" / "scene_001").mkdir(parents=True)
    out.mkdir(parents=True)
    (out / "final.mp4").write_bytes(b"v")
    (out / "manifest.json").write_text("{}")
    (work / "segments" / "scene_001" / "scene.png").write_bytes(b"p")
    monkeypatch.setenv("OUTPUT_DIR", str(tmp_path / "out"))
    monkeypatch.setenv("WORK_DIR", str(tmp_path / "work"))
    store = SupabaseStore()
    store.enabled = True
    store.client = _Recorder({"videos": {"video_storage_path": "u/videos/vid/final.mp4"},
                              "video_scenes": {"image_storage_path": "u/videos/vid/scenes/001.png"}})
    store.replace_video_scene("u", "vid", {"media_version": 2, "final_duration_seconds": 9},
                              {"index": 0, "title": "T", "narration": "N", "duration_seconds": 9})
    calls = store.client.calls
    assert ("upload", "u/videos/vid/final-v2.mp4") in calls and ("upload", "u/videos/vid/scenes/001-v2.png") in calls
    video_update = next(c for c in calls if c[0] == "videos" and c[1] == "update")
    assert video_update[2]["video_storage_path"] == "u/videos/vid/final-v2.mp4"
    assert video_update[2]["poster_storage_path"] == "u/videos/vid/scenes/001-v2.png"
    assert ("remove", ("u/videos/vid/final.mp4", "u/videos/vid/scenes/001.png")) == calls[-1]


def test_script_approval_releases_a_parked_job_now():
    store = SupabaseStore()
    store.enabled = True
    store.client = _Recorder()
    assert store.set_script_review("u", "job", {"approved": True})
    _, op, payload, filters = store.client.calls[-1]
    assert op == "update" and payload["script_review"] == {"approved": True} and "available_at" in payload
    assert ("status", "queued") in filters and ("stage", "review") in filters
    assert store.park_job_for_review("job", "w", {"s": 1}, {"p": 1}, "2026-12-10T10:00:00Z")
    assert store.client.calls[-1][1] == "park_video_job_for_review"
