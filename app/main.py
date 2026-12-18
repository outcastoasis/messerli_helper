from __future__ import annotations

import sys
import os
import importlib

from PySide6.QtCore import QTimer
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication

from app import __version__
from app.metadata import APP_GITHUB_UPDATES_ENABLED, APP_NAME, APP_USER_MODEL_ID
from app.startup import (
    SingleInstanceCoordinator,
    build_single_instance_key,
    create_startup_splash,
    update_startup_message,
)
from app.utils.paths import get_bundle_dir
from app.utils.startup_profile import StartupProfiler, get_auto_exit_delay_ms
from app.utils.windows import set_current_process_app_user_model_id

pyi_splash = None
if os.environ.get("_PYI_SPLASH_IPC"):
    try:  # pragma: no cover - available only in builds with boot splash
        pyi_splash = importlib.import_module("pyi_splash")
    except Exception:
        pyi_splash = None


def _update_bootloader_splash(message: str) -> None:
    if pyi_splash is None or not pyi_splash.is_alive():
        return
    try:
        pyi_splash.update_text(message)
    except Exception:
        pass


def _close_bootloader_splash() -> None:
    if pyi_splash is None or not pyi_splash.is_alive():
        return
    try:
        pyi_splash.close()
    except Exception:
        pass


def _network_self_check(target: str) -> int:
    """Diagnose für gebaute Versionen: ruft nur die öffentliche Login-Seite ab
    (ohne Anmeldung) und schreibt Ergebnis und Ladebildschirm-Zustand in ``target``."""
    import json
    import traceback

    lines: dict[str, object] = {
        "frozen": bool(getattr(sys, "frozen", False)),
        "executable": sys.executable,
        "splash_env": bool(os.environ.get("_PYI_SPLASH_IPC")) or pyi_splash is not None,
        "splash_alive": bool(pyi_splash is not None and pyi_splash.is_alive()),
    }
    _close_bootloader_splash()
    lines["splash_alive_after_close"] = bool(pyi_splash is not None and pyi_splash.is_alive())
    url = os.environ.get("MESSERLI_HELPER_NET_CHECK_URL", "").rstrip("/")
    try:
        import ssl
        import _ssl

        lines["openssl"] = ssl.OPENSSL_VERSION
        lines["ssl_module"] = getattr(_ssl, "__file__", "")
        lines["env_keys"] = sorted(
            key for key in os.environ if "SSL" in key.upper() or "PYI" in key.upper()
        )
        for label, factory in (
            ("ctx_tls_client", lambda: ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)),
            ("ctx_default", ssl.create_default_context),
        ):
            try:
                factory()
                lines[label] = "ok"
            except Exception as exc:
                lines[label] = f"{type(exc).__name__}: {exc} | errno={getattr(exc, 'errno', None)} filename={getattr(exc, 'filename', None)}"
    except Exception as exc:
        lines["ssl_diag"] = f"{type(exc).__name__}: {exc}"
    try:
        from app.integrations.messerli_web.certificate import build_session

        session = build_session("strict")
        response = session.get(f"{url}/Account/Login", timeout=(8, 20), allow_redirects=False)
        lines["result"] = f"HTTP {response.status_code}"
    except Exception as exc:  # Diagnose soll jeden Fehler festhalten
        lines["result"] = f"{type(exc).__name__}: {exc}"
        lines["traceback"] = traceback.format_exc()[-3000:]
    with open(target, "w", encoding="utf-8") as handle:
        json.dump(lines, handle, ensure_ascii=False, indent=2)
    return 0


def main() -> int:
    if os.environ.get("MESSERLI_HELPER_IMPORT_SMOKE") == "1":
        # Packaging smoke test: import the complete UI and security stack without
        # opening a window, touching user data, or contacting ZERF.
        from app.integrations.messerli_web.client import MesserliWebGateway  # noqa: F401
        from app.services.credential_service import CredentialService  # noqa: F401
        from app.ui.main_window import MainWindow  # noqa: F401

        importlib.import_module("keyring.backends.Windows")
        importlib.import_module("win32ctypes.pywin32.win32cred")

        return 0
    if os.environ.get("MESSERLI_HELPER_NET_CHECK"):
        return _network_self_check(os.environ["MESSERLI_HELPER_NET_CHECK"])
    profiler = StartupProfiler()
    profiler.checkpoint(
        "main.enter",
        frozen=bool(getattr(sys, "frozen", False)),
        has_meipass=bool(getattr(sys, "_MEIPASS", None)),
    )

    bundle_dir = get_bundle_dir()
    icon_path = bundle_dir / "packaging" / "windows" / "app.ico"
    _update_bootloader_splash("Starte Anwendung...")
    profiler.checkpoint("bootloader_splash.updated")
    set_current_process_app_user_model_id(APP_USER_MODEL_ID)

    app = QApplication(sys.argv)
    profiler.checkpoint("qapplication.created")
    app.setApplicationName(APP_NAME)
    app.setApplicationVersion(__version__)
    icon = QIcon(str(icon_path)) if icon_path.exists() else QIcon()
    if icon_path.exists():
        app.setWindowIcon(icon)

    instance_coordinator = SingleInstanceCoordinator(
        build_single_instance_key(APP_USER_MODEL_ID),
        app,
    )
    if not instance_coordinator.ensure_primary():
        profiler.checkpoint("single_instance.forwarded_to_running_app")
        _close_bootloader_splash()
        return 0
    profiler.checkpoint("single_instance.primary_ready")

    splash = create_startup_splash(
        APP_NAME,
        __version__,
        icon if not icon.isNull() else None,
    )
    splash.show()
    app.processEvents()
    profiler.checkpoint("qt_splash.visible")
    _close_bootloader_splash()

    update_startup_message(splash, "Initialisiere Anwendung...")
    app.processEvents()
    profiler.checkpoint("startup_message.initializing")

    from app.services.day_service import DayService
    from app.storage.json_store import JsonStorage
    from app.ui.main_window import MainWindow
    from app.utils.logging_config import configure_logging
    from app.utils.paths import get_default_data_dir

    profiler.checkpoint("startup_imports.loaded")

    data_dir = get_default_data_dir()
    configure_logging(data_dir / "logs" / "messerli-helper.log")
    profiler.checkpoint("logging.configured", data_dir=str(data_dir))

    update_startup_message(splash, "Lade gespeicherte Daten...")
    app.processEvents()
    storage = JsonStorage(
        data_dir,
        seed_template_file=bundle_dir / "examples" / "project_templates.json",
    )
    service = DayService(storage)
    profiler.checkpoint("storage_and_service.ready")

    update_startup_message(splash, "Initialisiere lokalen Hintergrunddienst...")
    app.processEvents()
    if APP_GITHUB_UPDATES_ENABLED:
        from app.services.update_service import GitHubReleaseUpdater

        updater = GitHubReleaseUpdater()
        profiler.checkpoint("updater.ready")
    else:
        updater = None
        profiler.checkpoint("github_updater.disabled_for_local_build")

    window = MainWindow(service, updater=updater)
    profiler.checkpoint("main_window.created")
    instance_coordinator.set_activation_handler(window.bring_to_front)
    window.show()
    splash.finish(window)
    profiler.checkpoint("main_window.visible")

    auto_exit_delay_ms = get_auto_exit_delay_ms()
    if auto_exit_delay_ms is not None:
        QTimer.singleShot(auto_exit_delay_ms, app.quit)
        profiler.checkpoint("auto_exit.scheduled", delay_ms=auto_exit_delay_ms)

    exit_code = app.exec()
    profiler.checkpoint("app.exec.finished", exit_code=exit_code)
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
