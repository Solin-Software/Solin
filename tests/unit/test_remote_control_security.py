from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from threading import Event

import pytest

from solin.core.remote_control.remembered import RememberedSessions, SessionStorageError
from solin.core.remote_control.security import (
    DEFAULT_SCRYPT_PARAMETERS,
    PASSWORD_MAX_LENGTH,
    PASSWORD_MIN_LENGTH,
    CredentialRecord,
    InMemorySessionStore,
    LoginRateLimiter,
    LoginRateLimitPolicy,
    PasswordValidationError,
    RemoteControlCredentialsStore,
    RemoteScope,
    ScryptParameters,
    ScryptPasswordHasher,
    SessionGenerationChangedError,
    SessionLimitReachedError,
    UsernameValidationError,
    format_global_management_id,
    normalize_username,
    parse_global_management_id,
    validate_password,
)
from solin.core.remote_control.settings import (
    REMOTE_CONTROL_PORT,
    NetworkInterfaceSelection,
    RemoteControlSettingsSnapshot,
    validate_location_name,
    validate_remote_profile_code,
)


@dataclass(slots=True)
class _Clock:
    value: float = 0.0

    def __call__(self) -> float:
        return self.value


def _credentials_store() -> RemoteControlCredentialsStore:
    hasher = ScryptPasswordHasher(ScryptParameters(n=1024))
    return RemoteControlCredentialsStore(password_hasher=hasher)


def test_username_and_password_validation_preserve_clear_contracts() -> None:
    assert normalize_username("  Control.Room_1 ") == "control.room_1"
    assert validate_password(" correct horse battery staple ") == (" correct horse battery staple ")
    assert PASSWORD_MIN_LENGTH == 6
    assert validate_password("123456") == "123456"

    for invalid in ("ab", "has spaces", "álvaro", "-operator", "operator!"):
        with pytest.raises(UsernameValidationError):
            normalize_username(invalid)

    for invalid_password in ("12345", "valid-length\n", "x" * (PASSWORD_MAX_LENGTH + 1)):
        with pytest.raises(PasswordValidationError):
            validate_password(invalid_password)


def test_default_password_hash_uses_required_scrypt_cost() -> None:
    assert (
        ScryptParameters(
            n=32_768,
            r=8,
            p=1,
            length=32,
            salt_length=16,
            max_memory_bytes=64 * 1024 * 1024,
        )
        == DEFAULT_SCRYPT_PARAMETERS
    )


def test_hasher_construction_does_not_run_scrypt_but_invalid_login_does_once(
    monkeypatch,
) -> None:
    derivations = []

    def derive(_password, _salt, parameters):
        derivations.append(parameters)
        return b"x" * parameters.length

    monkeypatch.setattr(ScryptPasswordHasher, "_derive", staticmethod(derive))
    store = RemoteControlCredentialsStore()

    assert derivations == []
    assert store.authenticate("operator", "valid password") is False
    assert derivations == [DEFAULT_SCRYPT_PARAMETERS]


def test_credentials_are_profile_scoped_versioned_and_never_store_plaintext() -> None:
    store = _credentials_store()
    password = "correct horse battery staple"

    record = store.create_record("  Operator.ONE ", password)
    assert not store.has_credentials()
    raw = record.serialize()
    store.set_record(CredentialRecord.deserialize(raw))
    assert password not in raw
    assert '"version":1' in raw
    assert '"algorithm":"scrypt"' in raw
    assert store.configured_username() == "operator.one"
    assert store.has_credentials() is True
    assert store.authenticate("OPERATOR.ONE", password) is True
    assert store.authenticate("operator.one", "incorrect password value") is False
    assert store.authenticate("different.user", password) is False


def test_media_and_timer_credentials_are_completely_isolated_per_scope() -> None:
    media_store = _credentials_store()
    timer_store = _credentials_store()
    media_store.set_record(media_store.create_record("media.op", "media-secret-pass"))
    timer_store.set_record(timer_store.create_record("timer.op", "timer-secret-pass"))

    assert media_store.authenticate("media.op", "media-secret-pass") is True
    assert media_store.authenticate("timer.op", "timer-secret-pass") is False
    assert timer_store.authenticate("timer.op", "timer-secret-pass") is True
    assert timer_store.authenticate("media.op", "media-secret-pass") is False

    media_store.set_record(None)
    assert media_store.has_credentials() is False
    assert timer_store.has_credentials() is True
    assert timer_store.authenticate("timer.op", "timer-secret-pass") is True

    global_id = format_global_management_id(RemoteScope.TIMER, "mgmt-123")
    assert global_id == "timer:mgmt-123"
    assert parse_global_management_id(global_id) == (RemoteScope.TIMER, "mgmt-123")
    assert parse_global_management_id("invalid-id") is None


def test_credentials_fail_closed_when_record_is_corrupt_and_can_be_cleared() -> None:
    store = _credentials_store()
    store.set_record(
        CredentialRecord.deserialize(
            '{"version":1,"username":"operator","password_envelope":{"algorithm":"scrypt"}}'
        )
    )
    assert not store.has_credentials()
    assert store.configured_username() == ""
    assert not store.authenticate("operator", "correct horse battery staple")
    store.set_record(store.create_record("operator", "correct horse battery staple"))
    store.set_record(None)
    assert not store.authenticate("operator", "correct horse battery staple")


def test_rotation_during_verification_rejects_the_inflight_login(monkeypatch) -> None:
    store = _credentials_store()
    store.set_record(store.create_record("operator", "old-password"))
    replacement = store.create_record("operator", "new-password")
    started, release = Event(), Event()
    verify = ScryptPasswordHasher.verify_password

    def blocked(self, password, envelope):
        started.set()
        assert release.wait(5)
        return verify(self, password, envelope)

    monkeypatch.setattr(ScryptPasswordHasher, "verify_password", blocked)
    with ThreadPoolExecutor(max_workers=1) as worker:
        login = worker.submit(store.authenticate, "operator", "old-password")
        try:
            assert started.wait(5)
            store.set_record(replacement)
        finally:
            release.set()
        assert not login.result()
    assert store.authenticate("operator", "new-password")


def test_session_store_does_not_extend_idle_deadline_on_reads_and_checks_csrf() -> None:
    clock = _Clock()
    tokens = iter(("session-one", "csrf-one"))
    sessions = InMemorySessionStore(
        absolute_ttl_seconds=25,
        idle_ttl_seconds=10,
        clock=clock,
        token_factory=lambda: next(tokens),
    )
    credentials = sessions.create("operator")

    assert credentials.session_token == "session-one"
    assert credentials.csrf_token == "csrf-one"
    clock.value = 9
    snapshot = sessions.resolve(credentials.session_token)
    assert snapshot is not None
    assert snapshot.last_activity_at == 0
    assert sessions.csrf_token(credentials.session_token) == credentials.csrf_token
    snapshot_after_bootstrap = sessions.resolve(credentials.session_token)
    assert snapshot_after_bootstrap is not None
    assert snapshot_after_bootstrap.last_activity_at == 0
    assert sessions.authorize_mutation(credentials.session_token, "wrong-token") is None

    touched = sessions.authorize_mutation(
        credentials.session_token,
        credentials.csrf_token,
    )
    assert touched is not None
    assert touched.last_activity_at == 9

    clock.value = 18.99
    assert sessions.resolve(credentials.session_token) is not None
    clock.value = 19
    assert sessions.resolve(credentials.session_token) is None
    assert sessions.csrf_token(credentials.session_token) is None
    assert sessions.active_count() == 0


def test_session_absolute_expiry_wins_over_recent_activity() -> None:
    clock = _Clock()
    tokens = iter(("session-one", "csrf-one"))
    sessions = InMemorySessionStore(
        absolute_ttl_seconds=20,
        idle_ttl_seconds=15,
        clock=clock,
        token_factory=lambda: next(tokens),
    )
    credentials = sessions.create("operator")

    clock.value = 14
    assert sessions.touch(credentials.session_token) is not None
    clock.value = 20

    assert sessions.resolve(credentials.session_token) is None


def test_session_limit_revoke_and_revoke_all_are_deterministic() -> None:
    tokens = iter(
        (
            "session-one",
            "csrf-one",
            "session-two",
            "csrf-two",
            "session-three",
            "csrf-three",
        )
    )
    sessions = InMemorySessionStore(max_sessions=2, token_factory=lambda: next(tokens))
    first = sessions.create("operator")
    second = sessions.create("operator")

    with pytest.raises(SessionLimitReachedError):
        sessions.create("operator")

    assert sessions.revoke(first.session_token) is True
    assert sessions.revoke(first.session_token) is False
    sessions.create("operator")
    assert sessions.active_count() == 2
    assert sessions.revoke_all() == 2
    assert sessions.resolve(second.session_token) is None


def test_session_inventory_uses_non_secret_management_ids_and_sanitized_metadata() -> None:
    tokens = iter(("bearer-secret", "csrf-secret"))
    monotonic = _Clock(10.0)
    wall = _Clock(1_721_130_400.0)
    sessions = InMemorySessionStore(
        clock=monotonic,
        wall_clock=wall,
        token_factory=lambda: next(tokens),
        management_id_factory=lambda: "management-public",
    )

    credentials = sessions.create(
        "operator",
        browser="Chrome\nInjected",
        platform="Android",
        client_mode="standalone",
        remote_address="192.168.1.45",
    )
    snapshot = sessions.active_sessions()[0]

    assert credentials.management_id == "management-public"
    assert len({credentials.management_id, credentials.session_token, credentials.csrf_token}) == 3
    assert snapshot.management_id == credentials.management_id
    assert snapshot.browser == "ChromeInjected"
    assert snapshot.platform == "Android"
    assert snapshot.client_mode == "standalone"
    assert snapshot.remote_address == "192.168.1.45"
    assert snapshot.created_at_utc == wall.value
    assert snapshot.last_activity_at_utc == wall.value
    assert not hasattr(snapshot, "session_token")
    assert not hasattr(snapshot, "csrf_token")

    generation = sessions.generation
    assert sessions.revoke_management_id(credentials.management_id)
    assert sessions.generation == generation
    assert sessions.active_sessions() == ()


def test_revoke_all_invalidates_session_creation_reserved_by_inflight_login() -> None:
    tokens = iter(("session-one", "csrf-one"))
    sessions = InMemorySessionStore(token_factory=lambda: next(tokens))
    login_generation = sessions.generation

    assert sessions.revoke_all() == 0

    with pytest.raises(SessionGenerationChangedError):
        sessions.create("operator", expected_generation=login_generation)

    assert sessions.active_count() == 0


def test_login_rate_limiter_combines_identity_and_global_sliding_windows() -> None:
    clock = _Clock()
    limiter = LoginRateLimiter(
        LoginRateLimitPolicy(per_identity_limit=2, global_limit=3, window_seconds=10),
        clock=clock,
    )

    assert limiter.attempt("192.168.1.20", " Operator ").allowed is True
    assert limiter.attempt("192.168.1.20", "operator").allowed is True
    denied_identity = limiter.attempt("192.168.1.20", "OPERATOR")
    assert denied_identity.allowed is False
    assert denied_identity.retry_after_seconds == 10

    assert limiter.attempt("192.168.1.21", "operator").allowed is True
    denied_global = limiter.attempt("192.168.1.22", "operator")
    assert denied_global.allowed is False
    assert denied_global.retry_after_seconds == 10

    clock.value = 10
    renewed = limiter.attempt("192.168.1.20", "operator")
    assert renewed.allowed is True
    assert renewed.remaining == 1


def test_login_rate_limiter_can_reset_one_identity_without_resetting_global_limit() -> None:
    limiter = LoginRateLimiter(LoginRateLimitPolicy(per_identity_limit=1, global_limit=3))

    assert limiter.attempt("192.168.1.20", "operator").allowed is True
    assert limiter.attempt("192.168.1.20", "operator").allowed is False
    limiter.reset_identity("192.168.1.20", "OPERATOR")
    assert limiter.attempt("192.168.1.20", "operator").allowed is True
    assert limiter.attempt("192.168.1.21", "operator").allowed is True
    assert limiter.attempt("192.168.1.22", "operator").allowed is False


def test_remote_control_defaults_to_disabled_on_a_fixed_port() -> None:
    snapshot = RemoteControlSettingsSnapshot()
    assert REMOTE_CONTROL_PORT == 8765
    assert not (
        snapshot.enabled or snapshot.media_enabled or snapshot.timer_enabled or snapshot.onboarding_seen
    )
    assert snapshot.network_selection is None
    assert snapshot.media_credentials is snapshot.timer_credentials is None


def test_remote_control_network_selection_is_atomic_versioned_and_validated() -> None:
    selection = NetworkInterfaceSelection.create("  {ADAPTER-GUID}  ", "192.168.50.12")
    assert selection.selection_key == "{ADAPTER-GUID}|192.168.50.12"
    assert NetworkInterfaceSelection.deserialize(selection.serialize()) == selection
    with pytest.raises(ValueError):
        NetworkInterfaceSelection.create("adapter", "8.8.8.8")
    raw = '{"version":1,"interface_identifier":"adapter","ipv4_address":"127.0.0.1"}'
    assert NetworkInterfaceSelection.deserialize(raw) is None


def test_location_uses_graphemes_and_profile_code_omits_confusable_characters() -> None:
    name = "a\u0301" * 8
    assert validate_location_name(f"  {name} ") == name
    for invalid in (name + "a", "x\ny"):
        with pytest.raises(ValueError):
            validate_location_name(invalid)
    validate_remote_profile_code("2AXY")
    for code in ("2AX", "2AXY5", "1BIL", "2axy"):
        with pytest.raises(ValueError):
            validate_remote_profile_code(code)


def test_remembered_sessions_restore_only_in_their_profile_scope_and_origin(tmp_path) -> None:
    credentials = _credentials_store()
    credentials.set_record(credentials.create_record("operator", "correct password"))
    clock = _Clock(100)
    wall = _Clock(1_730_000_000)
    lan = "https://192.168.1.30:8765"
    public = "https://remote.example"

    def open_store(origin=lan, scope=RemoteScope.MEDIA, profile="one"):
        store = InMemorySessionStore(
            directory=tmp_path,
            profile_id=profile,
            credentials=credentials,
            scope=scope,
            clock=clock,
            wall_clock=wall,
        )
        store.bind_origin(origin)
        return store

    store = open_store()
    temporary = store.create("operator")
    remembered = store.create("operator", stay_signed_in=True, browser="Firefox")
    store.suspend()
    for path in tmp_path.iterdir():
        contents = path.read_bytes()
        for secret in (remembered.session_token, remembered.csrf_token, temporary.session_token):
            assert secret.encode() not in contents
    assert not open_store(profile="two").active_sessions()
    assert not open_store(scope=RemoteScope.TIMER).active_sessions()
    other = open_store(public)
    assert other.resolve(remembered.session_token) is None
    assert not other.revoke(remembered.session_token)
    assert other.active_sessions()[0].management_id == remembered.management_id
    internet = other.create("operator", stay_signed_in=True)

    wall.value += 29 * 86400
    clock.value = 1
    restored = open_store()
    assert restored.resolve(temporary.session_token) is None
    assert restored.resolve(internet.session_token) is None
    csrf = restored.csrf_token(remembered.session_token)
    assert csrf and csrf != remembered.csrf_token
    assert not restored.authorize_mutation(remembered.session_token, remembered.csrf_token)
    snapshot = restored.authorize_mutation(remembered.session_token, csrf)
    assert snapshot and snapshot.browser == "Firefox"
    assert snapshot.absolute_expires_at == clock.value + 86400
    wall.value += 86400
    assert not restored.resolve(remembered.session_token)
    assert not open_store().active_sessions()


def test_offline_reset_and_late_cleanup_cannot_restore_or_delete_new_logins(tmp_path) -> None:
    credentials = _credentials_store()
    record = credentials.create_record("operator", "correct password")
    credentials.set_record(record)

    def open_store():
        store = InMemorySessionStore(directory=tmp_path, profile_id="one", credentials=credentials)
        store.bind_origin("https://remote.example")
        return store

    first = open_store()
    first.create("operator", stay_signed_in=True)
    offline = InMemorySessionStore(directory=tmp_path, profile_id="one", credentials=credentials)
    offline.invalidate()
    assert offline.flush_revocations()
    assert not open_store().active_sessions()

    store = open_store()
    previous = store.create("operator", stay_signed_in=True)
    generation = store.generation
    store.invalidate()
    assert not store.resolve(previous.session_token)
    with pytest.raises(SessionGenerationChangedError):
        store.create("operator", expected_generation=generation, stay_signed_in=True)
    current = store.create("operator", stay_signed_in=True)
    assert store.flush_revocations()
    assert [row.management_id for row in open_store().active_sessions()] == [current.management_id]
    credentials.set_record(credentials.create_record("operator", "new password"))
    assert not store.resolve(current.session_token)
    assert not open_store().active_sessions()
    credentials.set_record(record)
    assert not open_store().active_sessions()


def test_link_rotation_and_device_revocation_survive_late_activity_writes(tmp_path) -> None:
    credentials = _credentials_store()
    credentials.set_record(credentials.create_record("operator", "correct password"))
    public = "https://remote.example"
    lan = "https://192.168.1.30:8765"

    def open_store(origin):
        store = InMemorySessionStore(directory=tmp_path, profile_id="one", credentials=credentials)
        store.bind_origin(origin)
        return store

    first = open_store(lan)
    local = first.create("operator", stay_signed_in=True)
    first.touch(local.session_token)
    second = open_store(public)
    remote = second.create("operator", stay_signed_in=True)
    second.invalidate_origin(public)
    assert not second.resolve(remote.session_token)
    assert second.flush_revocations()
    assert open_store(lan).resolve(local.session_token)
    assert not open_store(public).resolve(remote.session_token)
    assert second.revoke_management_id(local.management_id)
    first.save_activity()
    assert not open_store(lan).active_sessions()


def test_invalidation_during_session_write_rejects_login_and_cleans_disk(tmp_path, monkeypatch) -> None:
    credentials = _credentials_store()
    credentials.set_record(credentials.create_record("operator", "correct password"))
    sessions = InMemorySessionStore(directory=tmp_path, profile_id="one", credentials=credentials)
    sessions.bind_origin("https://remote.example")
    started, release = Event(), Event()
    insert = RememberedSessions.replace

    def delayed(self, *args):
        insert(self, *args)
        started.set()
        assert release.wait(5)

    monkeypatch.setattr(RememberedSessions, "replace", delayed)
    with ThreadPoolExecutor(max_workers=2) as pool:
        login = pool.submit(sessions.create, "operator", stay_signed_in=True)
        try:
            assert started.wait(5)
            sessions.invalidate()
            cleanup = pool.submit(sessions.flush_revocations)
        finally:
            release.set()
        with pytest.raises(SessionGenerationChangedError):
            login.result()
        assert cleanup.result()
    sessions.bind_origin("https://remote.example")
    assert not sessions.active_sessions()


def test_replacement_is_atomic_at_capacity_and_revoked_cookie_cannot_be_reused(tmp_path, monkeypatch):
    credentials = _credentials_store()
    credentials.set_record(credentials.create_record("operator", "correct password"))
    sessions = InMemorySessionStore(
        directory=tmp_path, profile_id="one", credentials=credentials, max_sessions=1
    )
    origin = "https://remote.example"
    sessions.bind_origin(origin)
    initial = sessions.create("operator", stay_signed_in=True)
    with pytest.raises(SessionLimitReachedError):
        sessions.create("operator", stay_signed_in=True)

    def fail(*args):
        raise SessionStorageError

    with monkeypatch.context() as patch:
        patch.setattr(RememberedSessions, "replace", fail)
        with pytest.raises(SessionStorageError):
            sessions.create("operator", stay_signed_in=True, replace_token=initial.session_token)
    assert sessions.resolve(initial.session_token)
    replacement = sessions.create("operator", stay_signed_in=True, replace_token=initial.session_token)
    with pytest.raises(SessionGenerationChangedError):
        sessions.create("operator", stay_signed_in=True, replace_token=initial.session_token)
    sessions.bind_origin(origin)
    assert not sessions.resolve(initial.session_token)
    assert sessions.resolve(replacement.session_token)
    sessions.create("operator", replace_token=replacement.session_token)
    sessions.bind_origin(origin)
    assert not sessions.active_sessions()


def test_monotonic_expiry_survives_clock_rollback_and_listener_restart(tmp_path):
    credentials = _credentials_store()
    credentials.set_record(credentials.create_record("operator", "correct password"))
    clock = _Clock()
    wall = _Clock(1_730_000_000)
    origin = "https://remote.example"
    store = InMemorySessionStore(
        directory=tmp_path, profile_id="one", credentials=credentials, clock=clock, wall_clock=wall
    )
    store.bind_origin(origin)
    token = store.create("operator", stay_signed_in=True).session_token
    clock.value += 30 * 86400
    wall.value += 30 * 86400 - 60
    assert not store.resolve(token)
    store.suspend()
    store.save_activity()
    other = InMemorySessionStore(
        directory=tmp_path, profile_id="one", credentials=credentials, wall_clock=wall
    )
    other.bind_origin(origin)
    assert not other.resolve(token)
