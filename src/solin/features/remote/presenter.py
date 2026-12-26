"""Remote access settings and device supervision for one desktop profile."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from threading import Event
from typing import TYPE_CHECKING

from PySide6.QtCore import Property, QCoreApplication, QDateTime, QLocale, QObject, QTimer, QUrl, Signal, Slot

from solin.core.atomic import write_bytes_atomic
from solin.core.lan import (
    LanInterface,
    discover_lan_interfaces,
    resolve_selected_interface,
)
from solin.core.qr import qr_image
from solin.core.remote_control.features import DEFAULT_TIMER_REMOTE_FEATURE_FLAGS, TimerRemoteHandAlertPolicy
from solin.core.remote_control.security import (
    PASSWORD_MAX_LENGTH,
    PASSWORD_MIN_LENGTH,
    USERNAME_MAX_LENGTH,
    USERNAME_MIN_LENGTH,
    CredentialRecord,
    PasswordValidationError,
    RemoteControlCredentialsStore,
    RemoteScope,
    RemoteSessionInfo,
    UsernameValidationError,
    normalize_username,
    validate_password,
)
from solin.core.remote_control.settings import (
    REMOTE_CONTROL_PORT,
    NetworkInterfaceSelection,
    validate_location_name,
)
from solin.core.remote_control.urls import RemoteProfileRoutes, remote_https_origin
from solin.core.tasks import Tasks
from solin.platform.clipboard import copy_text

if TYPE_CHECKING:
    from solin.core.remote_control.server import RemoteControlServerBinding

    from ..profiles.session import ProfileSession
    from .host import RemoteHost


class RemoteAccess(QObject):
    changed = Signal()
    idle = Signal()

    def __init__(self, session: ProfileSession, directory: Path):
        super().__init__(session)
        self._session = session
        self._settings = session.settings
        self._directory = directory
        self._host: RemoteHost | None = None
        self._tasks = Tasks(self, concurrency=2)
        self._tasks.idle.connect(self.idle)
        self._interfaces: tuple[LanInterface, ...] = ()
        self._scan: Event | None = None
        self._closed = False
        self._saving = False
        self._error = ""
        self._destination = ""
        self._address = ""
        self._qr_source = ""
        self._qr_error = ""
        self._qr_job: Event | None = None
        self._onboard = False
        self._watch = QTimer(self, interval=15000)
        self._watch.timeout.connect(self._check)
        self._settings.remoteChanged.connect(self._configure)
        self._settings.languageChanged.connect(self._schedule_language)
        self._language = QTimer(self, singleShot=True)
        self._language.timeout.connect(self._translate)

    def profile_changed(self) -> None:
        if self._host:
            self._host.publish_profile()

    def start(self) -> None:
        if self._settings.remote.enabled:
            self._configure()

    @property
    def running(self) -> bool:
        return self._tasks.running or (self._host is not None and self._host.running)

    @property
    def serving(self) -> bool:
        return self._host is not None and self._host.binding is not None

    @property
    def _lan_binding(self) -> RemoteControlServerBinding | None:
        if self._settings.remote.internet or not self._host:
            return None
        from solin.core.remote_control.server import RemoteControlServerBinding

        binding = self._host.binding
        return binding if isinstance(binding, RemoteControlServerBinding) else None

    @property
    def _link_origin(self) -> str:
        options = self._settings.remote
        host = self._host
        if not options.internet or not options.enabled or not host or host.internet_status != "online":
            return ""
        from solin.core.remote_control.transport import InternetBinding

        return host.binding.origin if isinstance(host.binding, InternetBinding) else ""

    @Slot()
    def _schedule_language(self) -> None:
        # Qt installs the new translation catalog after the preference changes.
        self._language.start(0)

    @Slot()
    def _translate(self) -> None:
        if self._host:
            self._host.language_changed()
        self.changed.emit()

    @Slot()
    def _configure(self) -> None:
        if self._closed:
            return
        options = self._settings.remote
        selection = None if options.internet else options.network_selection
        apps = options.media_enabled or options.timer_enabled
        watching = options.enabled and (apps if options.internet else selection is not None)
        if options.internet:
            self._interfaces = ()
            if self._scan:
                self._scan.set()
                self._scan = None
        if watching and not self._watch.isActive():
            self._watch.start()
            if selection:
                self.refreshNetworks()
        elif not watching:
            self._watch.stop()
        interface = (
            resolve_selected_interface(selection.selection_key, self._interfaces)
            if selection and watching
            else None
        )
        # Keep session revocation available even before the selected network returns.
        if not self._host and options.enabled and apps:
            from .host import RemoteHost

            self._host = RemoteHost(self._session, self._directory, self)
            self._host.changed.connect(self._update)
            self._host.idle.connect(self.idle)
        if self._host:
            self._host.configure(options, interface)
        self._update()

    @Slot()
    def _update(self) -> None:
        if self._closed:
            return
        if self._destination and self._endpoint(self._destination) != self._address:
            self.closeQr()
        if self._onboard and self._lan_binding and not self._settings.remote.onboarding_seen:
            self._onboard = False
            self.openQr("setup")
        self.changed.emit()

    @Slot()
    def _check(self) -> None:
        if self._settings.remote.internet:
            if self._host:
                self._host.check()
        else:
            self.refreshNetworks()

    @Slot()
    def refreshNetworks(self) -> None:
        if self._closed or self._scan or self._settings.remote.internet:
            return

        def finished(interfaces: tuple[LanInterface, ...] | None) -> None:
            self._scan = None
            previous, self._interfaces = self._interfaces, interfaces or ()
            if previous != self._interfaces or (self._host and self._host.failure):
                self._configure()
            elif self._host:
                self._host.check()
            self.changed.emit()

        self._scan = self._tasks.start(lambda _: discover_lan_interfaces(), finished)

    @Slot(bool)
    def setInternet(self, internet: bool) -> None:
        options = self._settings.remote
        if self._closed or self._settings.frozen or options.internet == internet:
            return
        self._watch.stop()
        self._onboard = options.enabled and not internet
        self._error = ""
        self._settings.set_remote(replace(options, internet=internet))

    @Slot()
    def rotateLink(self) -> None:
        if not self._closed and not self._settings.frozen and self._host and self._link_origin:
            self._host.rotate_link()

    @Slot(str)
    def setNetwork(self, key: str) -> None:
        if self._settings.remote.internet:
            return
        candidate = resolve_selected_interface(key, self._interfaces)
        if key and not candidate:
            self.refreshNetworks()
            return
        selection = (
            NetworkInterfaceSelection.create(candidate.identifier, candidate.ipv4_address)
            if candidate
            else None
        )
        self._error = ""
        self._settings.set_remote(replace(self._settings.remote, network_selection=selection))

    @Slot(bool)
    def setEnabled(self, enabled: bool) -> None:
        self._onboard = enabled
        self._error = ""
        self._settings.set_remote(replace(self._settings.remote, enabled=enabled))

    @Slot(str, bool)
    def setScopeEnabled(self, scope: str, enabled: bool) -> None:
        options = self._settings.remote
        if scope == RemoteScope.MEDIA:
            updated = replace(options, media_enabled=enabled)
        elif scope == RemoteScope.TIMER:
            updated = replace(options, timer_enabled=enabled)
        else:
            return
        self._error = ""
        self._onboard = self._onboard or enabled
        self._settings.set_remote(updated)

    @Slot(str, result="QStringList")
    def appNames(self, location: str) -> list[str]:
        from .localization import remote_app_title

        try:
            name = validate_location_name(location)
        except ValueError:
            return []
        options = self._settings.remote
        return [
            remote_app_title(scope, name)
            for scope, enabled in (
                (RemoteScope.MEDIA, options.media_enabled),
                (RemoteScope.TIMER, options.timer_enabled),
            )
            if enabled
        ]

    def _reject(self, reason: str) -> bool:
        self._error = reason
        self.changed.emit()
        return False

    @Slot()
    def clearError(self) -> None:
        if self._error:
            self._error = ""
            self.changed.emit()

    @Slot(str, result=bool)
    def saveLocation(self, location: str) -> bool:
        try:
            updated = replace(self._settings.remote, location_name=validate_location_name(location))
        except ValueError:
            return self._reject(self.tr("Use up to eight characters on a single line."))
        return updated == self._settings.remote or self._settings.set_remote(updated)

    @Slot(str, str, str, str, result=bool)
    def saveCredentials(self, scope: str, username: str, password: str, confirmation: str) -> bool:
        if (
            self._closed
            or self._saving
            or self._settings.frozen
            or scope not in (RemoteScope.MEDIA, RemoteScope.TIMER)
        ):
            return False
        try:
            normalize_username(username)
            validate_password(password)
        except UsernameValidationError:
            return self._reject(
                self.tr(
                    "Use {minimum} to {maximum} characters. Start with a letter or number and use only a–z, 0–9, periods, underscores or hyphens."
                ).format(minimum=USERNAME_MIN_LENGTH, maximum=USERNAME_MAX_LENGTH)
            )
        except PasswordValidationError:
            return self._reject(self._password_hint())
        if password != confirmation:
            return self._reject(self.tr("The passwords do not match."))
        self._error = ""
        self._saving = True
        self.changed.emit()

        def saved(record: CredentialRecord | None) -> None:
            self._saving = False
            options = self._settings.remote
            if record is None or not self._settings.set_remote(
                replace(options, media_credentials=record)
                if scope == RemoteScope.MEDIA
                else replace(options, timer_credentials=record)
            ):
                self._error = self.tr("Could not save the credentials. Try again.")
            self.changed.emit()

        self._tasks.start(lambda _: RemoteControlCredentialsStore().create_record(username, password), saved)
        return True

    def _password_hint(self) -> str:
        return self.tr(
            "Use {minimum} to {maximum} characters without line breaks or control characters."
        ).format(minimum=PASSWORD_MIN_LENGTH, maximum=PASSWORD_MAX_LENGTH)

    def _endpoint(self, destination: str) -> str:
        if destination == "setup":
            binding = self._lan_binding
            return binding.setup_url if binding else ""
        host = self._host
        if not host or not host.binding:
            return ""
        if self._settings.remote.internet and not self._link_origin:
            return ""
        if destination == RemoteScope.MEDIA and host.serving(RemoteScope.MEDIA):
            return host.binding.media_url
        if destination == RemoteScope.TIMER and host.serving(RemoteScope.TIMER):
            return host.binding.timer_url
        return ""

    def _address_for(self, destination: str) -> str:
        if destination == "setup" or self._settings.remote.internet:
            return self._endpoint(destination)
        selection = self._settings.remote.network_selection
        code = self._settings.remote_code
        if not selection or not code or destination not in RemoteScope:
            return ""
        origin = remote_https_origin(str(selection.ipv4_address), REMOTE_CONTROL_PORT)
        return RemoteProfileRoutes(code).app_url(origin, RemoteScope(destination))

    @Slot(str, result=bool)
    def copyAddress(self, destination: str) -> bool:
        return copy_text(self._address_for(destination))

    @Slot(str)
    def openQr(self, destination: str) -> None:
        if not (address := self._endpoint(destination)) or self._closed:
            return
        if self._qr_job:
            self._qr_job.set()
        self._destination = destination
        self._address = address
        self._qr_source = self._qr_error = self._error = ""

        def ready(source: str | None) -> None:
            self._qr_source = source or ""
            self._qr_job = None
            if not source:
                self._qr_error = self.tr("QR code unavailable. Use the address below.")
            self.changed.emit()

        self._qr_job = self._tasks.start(lambda _: qr_image(address), ready)
        self.changed.emit()

    @Slot()
    def closeQr(self) -> None:
        if self._qr_job:
            self._qr_job.set()
            self._qr_job = None
        self._destination = self._address = self._qr_source = self._qr_error = ""
        self.changed.emit()

    @Slot()
    def completeSetup(self) -> None:
        if self._destination == "setup":
            self._settings.set_remote(replace(self._settings.remote, onboarding_seen=True))
            self.closeQr()

    @Slot(QUrl)
    def saveCertificate(self, file: QUrl) -> None:
        binding = self._lan_binding
        if not file.isLocalFile() or not binding or self._closed:
            return
        path = Path(file.toLocalFile())
        identity = binding.tls_identity

        def save(_: Event) -> bool:
            write_bytes_atomic(path, identity.trust_certificate_der())
            return True

        def saved(ok: bool | None) -> None:
            if not ok:
                self._reject(self.tr("Could not save the certificate. Choose a different folder."))

        self._tasks.start(save, saved)

    @Slot(str)
    def disconnectSession(self, identifier: str) -> None:
        if identifier and self._host:
            self._host.revoke(identifier)

    @Slot()
    def disconnectAll(self) -> None:
        if self._host:
            self._host.revoke()

    def _status(self) -> tuple[str, str]:
        options = self._settings.remote
        if not options.enabled:
            if options.internet:
                return "off", self.tr("Enable remote control to connect over the internet.")
            return "off", self.tr("Enable remote control to use a phone or tablet on your private network.")
        if not options.internet:
            if not options.network_selection:
                return "pending", self.tr("Select a private network to start remote control.")
            if self._scan and not self._interfaces:
                return "pending", self.tr("Checking the selected network…")
            if not resolve_selected_interface(options.network_selection.selection_key, self._interfaces):
                return "error", self.tr("The selected network is unavailable.")
            if self._host and self._host.failure:
                return "error", self.tr("Could not start remote control. Check the network and port 8765.")
            if self._host and self._host.renewal_failed:
                return "error", self.tr("Certificate renewal failed. Solin will retry automatically.")
        if not options.media_enabled and not options.timer_enabled:
            return "ready", self.tr("Enable Media or Timer to accept connections.")
        if options.internet and self._host:
            match self._host.internet_status:
                case "unavailable":
                    return "error", self.tr("Internet access is unavailable in this installation.")
                case "refused":
                    return "error", QCoreApplication.translate("RoomActions", "Connection refused")
                case "failed":
                    return "error", QCoreApplication.translate("_RemoteControlWeb", "Connection failed.")
                case "rotating":
                    return "pending", self.tr("Generating a new link…")
                case "connecting":
                    return "pending", QCoreApplication.translate("RoomActions", "Connecting…")
        if self._host and self._host.media.catalog_failed:
            return "error", self.tr("Could not load the media catalog. Solin will retry automatically.")
        if self._link_origin:
            return "running", QCoreApplication.translate("RoomActions", "Connected")
        if self._lan_binding:
            return "running", self.tr("Remote control is running on your private network.")
        if (options.media_enabled and not options.media_credentials) or (
            options.timer_enabled
            and not options.timer_credentials
            and DEFAULT_TIMER_REMOTE_FEATURE_FLAGS.require_credentials
        ):
            return "pending", self.tr("Set up access credentials for the enabled apps.")
        return "pending", self.tr("Starting remote control…")

    def _device(self, device: RemoteSessionInfo) -> dict[str, object]:
        locale = (
            QLocale(self._settings.data.options.language)
            if self._settings.data.options.language
            else QLocale.system()
        )
        date = QDateTime.fromSecsSinceEpoch(int(device.last_activity_at_utc))
        pending = self._host.pending if self._host else set()
        return {
            "id": device.global_management_id,
            "scope": device.scope.value,
            "label": " · ".join(filter(None, (device.browser, device.platform))) or device.principal,
            "address": device.remote_address,
            "connected": device.connected_socket_count > 0,
            "activity": locale.toString(date, QLocale.FormatType.ShortFormat),
            "pending": "" in pending or device.global_management_id in pending,
        }

    @Property(dict, notify=changed)
    def state(self) -> dict[str, object]:
        options = self._settings.remote
        selected = None if options.internet else options.network_selection
        choices = [
            {"value": i.selection_key, "label": f"{i.display_name} · {i.ipv4_address}"}
            for i in self._interfaces
        ]
        if selected and not resolve_selected_interface(selected.selection_key, self._interfaces):
            choices.append({"value": selected.selection_key, "label": str(selected.ipv4_address)})
        kind, message = self._status()
        host = self._host
        binding = self._lan_binding
        fingerprint = binding.tls_identity.trust_anchor_fingerprint_sha256 if binding else ""
        code = ""
        if fingerprint:
            from solin.core.remote_control.certificates import verification_code

            code = verification_code(fingerprint)
        state: dict[str, object] = {
            "enabled": options.enabled,
            "internet": options.internet,
            "linkOrigin": self._link_origin,
            "network": selected.selection_key if selected else "",
            "networkOptions": choices,
            "statusKind": kind,
            "statusMessage": message,
            "busy": self._saving,
            "locationName": options.location_name,
            "error": self._error,
            "passwordHint": self._password_hint(),
            "setupEnabled": binding is not None,
            "qrDestination": self._destination,
            "qrAddress": self._address,
            "qrSource": self._qr_source,
            "qrError": self._qr_error,
            "fingerprint": fingerprint,
            "verificationCode": code,
            "sessions": [self._device(row) for row in host.sessions] if host else [],
            "timerViewers": host.public_viewers if host else 0,
            "publicHandNames": DEFAULT_TIMER_REMOTE_FEATURE_FLAGS.hand_alert_policy
            == TimerRemoteHandAlertPolicy.PUBLIC_NAMES,
            "sessionError": self.tr("Could not disconnect the device. Try again.")
            if host and host.revocation_failed
            else "",
        }
        for scope, enabled, record in (
            (RemoteScope.MEDIA, options.media_enabled, options.media_credentials),
            (RemoteScope.TIMER, options.timer_enabled, options.timer_credentials),
        ):
            endpoint = self._endpoint(scope)
            state[scope.value] = {
                "enabled": enabled,
                "username": record.username if record else "",
                "credentialsRequired": scope == RemoteScope.MEDIA
                or DEFAULT_TIMER_REMOTE_FEATURE_FLAGS.require_credentials,
                "endpoint": endpoint if options.internet else self._address_for(scope),
                "qrEnabled": bool(endpoint),
            }
        return state

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            self._watch.stop()
            self._language.stop()
            self._tasks.close()
            if self._host:
                self._host.stop()

    def shutdown(self) -> None:
        self.close()
        self._tasks.shutdown()
        if self._host:
            self._host.shutdown()
