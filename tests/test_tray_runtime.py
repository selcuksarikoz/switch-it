"""Tray runtime lifecycle, image loading and CLI entry behavior."""

import io
import os
import queue
import sys
import threading
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock, patch

from switch_it_lib import bundle, tray
from switch_it_lib.alarms import AlarmStore
from switch_it_lib.tray_settings import TraySettings


class Item:
    def __init__(self, text, action=None, **options):
        self.text, self.action, self.options = text, action, options


class Menu:
    SEPARATOR = object()

    def __init__(self, *items):
        self.items = items


class FakeIcon:
    def __init__(self, name, image, title, menu=None):
        self.name = name
        self.image = image
        self.title = title
        self.menu = menu
        self.updated = 0
        self.visible = False
        self.stopped = False
        self.run_error = None
        self.setup = None
        self.notifications = []
        self.status_text = ""
        self.status_provider = None

    def set_status_text(self, text, provider=None):
        self.status_text, self.status_provider = text, provider

    def update_menu(self):
        self.updated += 1

    def notify(self, message, title=None):
        self.notifications.append((message, title))

    def stop(self):
        self.stopped = True

    def run(self, setup=None):
        self.setup = setup
        if self.run_error:
            raise self.run_error
        setup(self)


def sample_data():
    data = {}
    for provider, name in (
        ("codex", "work"),
        ("claude", "work"),
        ("agy", "work"),
    ):
        data[provider] = {
            "accounts": [
                {
                    "name": name,
                    "email": f"{name}@example.test",
                    "selected": True,
                }
            ],
            "current": f"{name}@example.test",
            "error": None,
            "usage": {
                "error": None,
                "buckets": [
                    {
                        "name": provider,
                        "plan": None,
                        "credits": None,
                        "windows": [
                            {
                                "window": "primary",
                                "duration_minutes": 300,
                                "remaining_percent": 75,
                                "resets_at": None,
                            }
                        ],
                    }
                ],
            },
        }
    data["updated_at"] = "2026-01-01T12:34:56+00:00"
    return data


def make_app(data=None):
    app = object.__new__(tray.TrayApp)
    app.api = SimpleNamespace(MenuItem=Item, Menu=Menu)
    app.data = data if data is not None else sample_data()
    app.message = "Ready"
    app.busy = False
    app.stopping = threading.Event()
    app.commands = queue.Queue()
    app.interval = 120
    app.worker = None
    app.alarms = AlarmStore(Path(os.devnull))
    app.settings = TraySettings(Path(os.devnull))
    app.status_text_supported = False
    app.icon = FakeIcon("switch-it", "image", "switch-it", menu=app.menu())
    app.on_ui = lambda callback: callback()
    return app


class IconClassTests(unittest.TestCase):
    def test_non_macos_returns_pystray_icon_class(self):
        plain = type("PlainIcon", (), {})
        with patch.object(tray.sys, "platform", "linux"):
            self.assertIs(tray._icon_class(SimpleNamespace(Icon=plain)), plain)

    def test_macos_sets_accessory_policy_and_marks_image_template(self):
        policy_calls = []
        application = SimpleNamespace(
            setActivationPolicy_=lambda value: policy_calls.append(value)
        )
        appkit = ModuleType("AppKit")
        appkit.NSApplication = SimpleNamespace(sharedApplication=lambda: application)
        appkit.NSApplicationActivationPolicyAccessory = 1
        appkit.NSImageLeading = 2

        class BaseIcon:
            def __init__(self, name, image, title, menu=None):
                self._icon_image = SimpleNamespace(template=False)
                self._icon = image
                self.visible = False
                self._status_bar = SimpleNamespace(thickness=lambda: 22)

            def _update_title(self):
                self.title_updated = True

            def _assert_image(self):
                self.asserted = True

        def set_template(value):
            BaseIcon.last_template = value

        base = SimpleNamespace(Icon=BaseIcon)
        with (
            patch.dict(sys.modules, {"AppKit": appkit}),
            patch.object(tray.sys, "platform", "darwin"),
        ):
            result = tray._icon_class(base)
        self.assertEqual(policy_calls, [1])
        self.assertTrue(issubclass(result, BaseIcon))
        icon = result("switch-it", object(), "switch-it", menu=None)
        button = Mock()
        icon._status_item = SimpleNamespace(button=lambda: button)
        icon._icon_image = SimpleNamespace(setTemplate_=set_template)
        icon._assert_image()
        self.assertTrue(icon.asserted)
        self.assertTrue(BaseIcon.last_template)
        button.setImage_.assert_called_with(icon._icon_image)
        icon._update_title()
        button.setTitle_.assert_called_with("")
        self.assertTrue(icon.title_updated)
        with patch.object(tray, "_provider_image", return_value="COMBINED") as compose:
            icon.set_status_text("work · 5h 68% left", "codex")
            button.setTitle_.assert_called_with(" work · 5h 68% left")
            button.setImagePosition_.assert_called_with(2)
            self.assertEqual(compose.call_count, 1)
            icon.visible = True
            icon.set_status_text("personal · 5h 50% left", "codex")
            button.setImage_.assert_called_with("COMBINED")
            self.assertEqual(compose.call_count, 1)
            icon.set_status_text("work · Week 80% left", "claude")
            self.assertEqual(compose.call_count, 2)
            icon.set_status_text("")
            button.setImage_.assert_called_with(icon._icon_image)
            button.setTitle_.assert_called_with("")
            self.assertEqual(compose.call_count, 2)


class TrayAppLifecycleTests(unittest.TestCase):
    def test_init_builds_icon_and_initial_menu(self):
        data = sample_data()
        api = SimpleNamespace(MenuItem=Item, Menu=Menu)
        alarms = Mock()
        alarms.threshold = None
        with (
            patch.object(tray, "_icon_class", return_value=FakeIcon),
            patch.object(tray, "snapshot", return_value=data),
            patch.object(tray, "AlarmStore", return_value=alarms) as factory,
        ):
            app = tray.TrayApp(api, "IMAGE", 90)
        factory.assert_called_once_with()
        self.assertIs(app.alarms, alarms)
        self.assertEqual(app.interval, 90)
        self.assertIs(app.data, data)
        self.assertEqual(app.message, "Ready")
        self.assertFalse(app.busy)
        self.assertIsNone(app.worker)
        self.assertFalse(app.stopping.is_set())
        self.assertTrue(app.commands.empty())
        self.assertEqual(app.icon.name, "switch-it")
        self.assertEqual(app.icon.image, "IMAGE")
        self.assertEqual(app.icon.title, "switch-it · work")
        self.assertIsInstance(app.icon.menu, Menu)

    def test_on_ui_runs_immediately_off_macos_and_schedules_on_macos(self):
        scheduled = []
        helper = ModuleType("PyObjCTools")
        helper.AppHelper = SimpleNamespace(
            callAfter=lambda callback: scheduled.append(callback)
        )
        pack = ModuleType("PyObjCTools")
        pack.AppHelper = helper.AppHelper
        app = object.__new__(tray.TrayApp)
        callback = Mock()
        with patch.object(tray.sys, "platform", "linux"):
            app.on_ui(callback)
        callback.assert_called_once_with()
        callback.reset_mock()
        with (
            patch.object(tray.sys, "platform", "darwin"),
            patch.dict(sys.modules, {"PyObjCTools": pack}),
        ):
            app.on_ui(callback)
        callback.assert_not_called()
        self.assertEqual(scheduled, [callback])
        scheduled[0]()
        callback.assert_called_once_with()

    def test_publish_updates_title_menu_and_busy_state(self):
        app = make_app()
        app.busy = True
        changed = sample_data()
        changed["codex"]["accounts"][0]["name"] = "personal"
        app.publish(changed, "Selected Codex: personal")
        self.assertIs(app.data, changed)
        self.assertEqual(app.message, "Selected Codex: personal")
        self.assertFalse(app.busy)
        self.assertEqual(app.icon.title, "switch-it · personal")
        self.assertIsInstance(app.icon.menu, Menu)
        self.assertEqual(app.icon.updated, 1)

    def test_publish_without_selected_codex_uses_plain_title(self):
        app = make_app()
        data = sample_data()
        data["codex"]["accounts"][0]["selected"] = False
        app.publish(data, "Updated")
        self.assertEqual(app.icon.title, "switch-it")

    def test_publish_is_ignored_after_shutdown(self):
        app = make_app()
        app.busy = True
        app.stopping.set()
        app.publish(sample_data(), "Updated")
        self.assertEqual(app.message, "Ready")
        self.assertTrue(app.busy)
        self.assertEqual(app.icon.updated, 0)

    def test_request_queues_switch_or_refresh_and_blocks_while_busy(self):
        app = make_app()
        app.request("claude", "personal")
        self.assertTrue(app.busy)
        self.assertEqual(app.message, "Switching to personal…")
        self.assertEqual(app.commands.get_nowait(), ("claude", "personal"))
        self.assertEqual(app.icon.updated, 1)
        app.request("codex", "work")
        self.assertEqual(app.message, "Switching to personal…")
        self.assertTrue(app.commands.empty())

        app.busy = False
        app.request()
        self.assertTrue(app.busy)
        self.assertEqual(app.message, "Refreshing…")
        self.assertEqual(app.commands.get_nowait(), (None, None))
        self.assertEqual(app.icon.updated, 2)

        app.busy = False
        app.stopping.set()
        app.request()
        self.assertFalse(app.busy)
        self.assertEqual(app.commands.qsize(), 0)

    def test_work_refreshes_on_timeout_then_stops(self):
        app = make_app()
        app.interval = 0.01
        callbacks = []

        def on_ui(callback):
            callbacks.append(callback)
            app.stopping.set()

        app.on_ui = on_ui
        app.work()
        self.assertEqual(callbacks, [app.request])

    def test_manual_and_periodic_refresh_publish_latest_compact_status(self):
        for automatic in (False, True):
            with self.subTest(automatic=automatic):
                app = make_app()
                app.status_text_supported = True
                app.settings.provider = "agy"
                app.interval = 0.01
                app.refresh_menu()
                self.assertEqual(app.icon.status_text, "work · 5h 75%")
                fresh = sample_data()
                fresh["agy"]["accounts"] = []
                fresh["agy"]["current"] = None
                fresh["agy"]["usage"]["buckets"][0]["windows"][0][
                    "remaining_percent"
                ] = 12.4
                fresh["updated_at"] = "2026-12-23T12:36:00+01:00"
                publish = app.publish

                def stop_after_publish(*args, publish=publish, app=app):
                    publish(*args)
                    app.stopping.set()

                app.publish = stop_after_publish
                if not automatic:
                    app.request()
                with patch.object(tray, "snapshot", return_value=fresh) as refresh:
                    app.work()
                refresh.assert_called_once_with(include_usage=True)
                self.assertEqual(app.icon.status_text, "5h 12.4%")
                self.assertEqual(app.icon.status_provider, "agy")
                self.assertIn("Updated 2026-12-23 12:36:00+01:00", app.icon.title)
                self.assertFalse(app.busy)

    def test_work_handles_refresh_and_switch_failures(self):
        app = make_app()
        app.publish = Mock()
        app.commands.put((None, None))
        app.commands.put(None)
        fresh = sample_data()
        with patch.object(tray, "snapshot", return_value=fresh) as snapshot:
            app.work()
        snapshot.assert_called_once_with(include_usage=True)
        app.publish.assert_called_once_with(fresh, "Updated", None)

        for provider, handler_attribute, failure, expected in (
            (
                "codex",
                "run",
                None,
                "Switch failed. Refresh and retry.",
            ),
            ("claude", "run", OSError("disk full"), "disk full"),
        ):
            with self.subTest(provider=provider, failure=failure):
                app = make_app()
                app.publish = Mock()
                app.commands.put((provider, "work"))
                app.commands.put(None)
                fallback = sample_data()
                if failure is None:
                    handler_patch = patch.object(
                        getattr(tray, provider), handler_attribute, return_value=1
                    )
                else:
                    handler_patch = patch.object(
                        getattr(tray, provider), handler_attribute, side_effect=failure
                    )
                with (
                    handler_patch,
                    patch.object(tray, "snapshot", return_value=fallback) as snapshot,
                ):
                    app.work()
                snapshot.assert_called_once_with()
                app.publish.assert_called_once_with(
                    fallback,
                    expected,
                    ("Could not switch account", expected),
                )

    def test_work_announces_successful_switch(self):
        app = make_app()
        app.publish = Mock()
        app.commands.put(("claude", "personal"))
        app.commands.put(None)
        fresh = sample_data()
        with (
            patch.object(tray.claude, "run", return_value=0) as switch,
            patch.object(tray, "snapshot", return_value=fresh),
        ):
            app.work()
        switch.assert_called_once_with(["use", "personal", "--no-start"])
        app.publish.assert_called_once_with(
            fresh,
            "Selected Claude: personal",
            ("Account switched", "Claude · personal is now active."),
        )

    def test_work_requests_keychain_access_then_refreshes_usage(self):
        app = make_app()
        app.publish = Mock()
        app.commands.put(tray.KEYCHAIN_COMMAND)
        app.commands.put(None)
        fresh = sample_data()
        directory = Path("/profiles/work")
        with (
            patch.object(tray.claude_usage, "selected_profile", return_value=directory),
            patch.object(tray.claude_usage, "request_keychain_access") as request,
            patch.object(tray, "snapshot", return_value=fresh) as snapshot,
        ):
            app.work()
        request.assert_called_once_with(directory)
        snapshot.assert_called_once_with(include_usage=True)
        app.publish.assert_called_once_with(fresh, "Keychain access OK", None)

    def test_work_keeps_keychain_retry_available_when_access_fails(self):
        app = make_app()
        app.publish = Mock()
        app.commands.put(tray.KEYCHAIN_COMMAND)
        app.commands.put(None)
        message = (
            "Keychain did not answer in time. Allow Claude profile access in Keychain."
        )
        with (
            patch.object(
                tray.claude_usage, "selected_profile", return_value=Path("/p/work")
            ),
            patch.object(
                tray.claude_usage,
                "request_keychain_access",
                side_effect=tray.claude_usage.UsageUnavailable(message),
            ),
            patch.object(tray, "snapshot", side_effect=lambda: sample_data()),
        ):
            app.work()
        data, published, notification = app.publish.call_args.args
        self.assertEqual(published, message)
        self.assertEqual(notification, ("Keychain access not granted", message))
        self.assertEqual(data["claude"]["usage"], {"buckets": [], "error": message})

    def test_publish_sends_switch_notification_before_alarm_notifications(self):
        app = make_app()
        app.alarms.check = Mock(
            return_value=[("Quota alert · Codex · work", "5h 8% left")]
        )
        app.publish(
            sample_data(),
            "Selected Codex: work",
            ("Account switched", "Codex · work is now active."),
        )
        self.assertEqual(
            app.icon.notifications,
            [
                ("Codex · work is now active.", "Account switched"),
                ("5h 8% left", "Quota alert · Codex · work"),
            ],
        )

    def test_notify_tolerates_missing_or_failing_native_notifications(self):
        app = make_app()
        app.icon = SimpleNamespace()
        app.notify("Title", "Message")
        app.icon = SimpleNamespace(notify=Mock(side_effect=RuntimeError("nope")))
        app.notify("Title", "Message")
        app.icon.notify.assert_called_once_with("Message", "Title")
        self.assertEqual(app.notification_error, "nope")

    def test_quit_stops_worker_and_icon(self):
        app = make_app()
        app.quit()
        self.assertTrue(app.stopping.is_set())
        self.assertEqual(app.commands.get_nowait(), None)
        self.assertTrue(app.icon.stopped)

    def test_run_starts_worker_and_joins_it_on_exit(self):
        app = make_app()
        app.work = Mock()
        app.request = Mock()
        scheduled = []
        app.on_ui = lambda callback: scheduled.append(callback)
        started = []

        class FakeThread:
            def __init__(self, target, name):
                self.target = target
                self.name = name
                self.joined = False

            def start(self):
                started.append(self)

            def join(self):
                self.joined = True

        with patch.object(tray.threading, "Thread", FakeThread):
            app.run()
        self.assertTrue(app.icon.visible)
        self.assertEqual(len(started), 1)
        self.assertIs(started[0].target, app.work)
        self.assertEqual(started[0].name, "switch-it-refresh")
        self.assertTrue(started[0].joined)
        self.assertTrue(app.stopping.is_set())
        self.assertEqual(app.commands.get_nowait(), None)
        self.assertEqual(scheduled, [app.request])

    def test_run_cleans_up_even_if_native_run_fails_before_setup(self):
        app = make_app()
        app.icon.run_error = RuntimeError("native failure")
        with self.assertRaisesRegex(RuntimeError, "native failure"):
            app.run()
        self.assertIsNone(app.worker)
        self.assertTrue(app.stopping.is_set())
        self.assertEqual(app.commands.get_nowait(), None)

    def test_run_returns_cleanly_if_native_run_returns_without_setup(self):
        app = make_app()
        app.icon.run = Mock(return_value=None)
        app.run()
        self.assertIsNone(app.worker)
        self.assertTrue(app.stopping.is_set())
        self.assertEqual(app.commands.get_nowait(), None)


class TrayImageTests(unittest.TestCase):
    def test_provider_image_uses_only_the_provider_artwork_as_a_retina_template(self):
        appkit, foundation = (ModuleType(name) for name in ("AppKit", "Foundation"))
        native = Mock()
        appkit.NSImage = Mock()
        appkit.NSImage.alloc.return_value.initWithData_.return_value = native
        foundation.NSData = SimpleNamespace(
            dataWithBytes_length_=lambda data, length: data
        )
        with patch.dict(sys.modules, {"AppKit": appkit, "Foundation": foundation}):
            for provider in ("codex", "claude", "agy"):
                self.assertIs(tray._provider_image(provider, 22), native)
                artwork = (
                    tray.files("switch_it_lib")
                    .joinpath("assets", "providers", f"{provider}.png")
                    .read_bytes()
                )
                appkit.NSImage.alloc.return_value.initWithData_.assert_called_with(
                    artwork
                )
        native.setSize_.assert_called_with((16, 16))
        native.setTemplate_.assert_called_with(True)

    def test_image_loads_platform_asset_and_converts_to_rgba(self):
        opened = []
        converted = []

        def fake_open(stream):
            opened.append(stream)
            return SimpleNamespace(
                convert=lambda mode: converted.append(mode) or "RGBA"
            )

        pil = ModuleType("PIL")
        pil.Image = SimpleNamespace(open=fake_open)
        for platform, asset in (
            ("darwin", "switch-it-tray.png"),
            ("linux", "switch-it.png"),
        ):
            with self.subTest(platform=platform):
                opened.clear()
                converted.clear()
                with (
                    patch.dict(sys.modules, {"PIL": pil}),
                    patch.object(tray.sys, "platform", platform),
                ):
                    self.assertEqual(tray._image(), "RGBA")
                self.assertEqual(converted, ["RGBA"])
                self.assertEqual(len(opened), 1)
                self.assertTrue(opened[0].name.endswith(asset))
                self.assertTrue(opened[0].closed)


class TrayRunTests(unittest.TestCase):
    def test_build_app_is_macos_only_and_requires_uv(self):
        with (
            patch.object(tray.sys, "platform", "linux"),
            self.assertRaisesRegex(ValueError, "macOS only"),
        ):
            tray.run(["--build-app"])
        with (
            patch.object(tray.sys, "platform", "darwin"),
            patch.object(tray.shutil, "which", return_value=None),
            self.assertRaisesRegex(ValueError, "Install uv"),
        ):
            tray.run(["--build-app"])

    def test_build_app_uses_default_or_custom_destination(self):
        destination = Path("/tmp/Custom.app")
        with (
            patch.object(tray.sys, "platform", "darwin"),
            patch.object(tray.shutil, "which", return_value="/usr/bin/uv"),
            patch.object(bundle, "build_app", return_value=destination) as build,
            patch.object(tray, "notice") as notice,
        ):
            self.assertEqual(tray.run(["--build-app"]), 0)
            build.assert_called_once_with(
                sys.argv[0],
                "dist/Switch-it.app",
                "/usr/bin/uv",
                tray.TRAY_DEPENDENCIES,
            )
            build.reset_mock()
            notice.reset_mock()
            self.assertEqual(tray.run(["--build-app", "/tmp/Custom.app"]), 0)
            build.assert_called_once_with(
                sys.argv[0],
                "/tmp/Custom.app",
                "/usr/bin/uv",
                tray.TRAY_DEPENDENCIES,
            )
            self.assertEqual(notice.call_count, 2)
            self.assertIn("Built:", notice.call_args_list[0].args[0])
            self.assertIn("/tmp/Custom.app", notice.call_args_list[0].args[0])

    def test_interval_must_be_at_least_thirty_seconds(self):
        stderr = io.StringIO()
        with redirect_stderr(stderr), self.assertRaises(SystemExit) as caught:
            tray.run(["--interval", "29"])
        self.assertEqual(caught.exception.code, 2)
        self.assertIn("at least 30 seconds", stderr.getvalue())

    def test_missing_dependencies_bootstrap_with_uv(self):
        entry = Path(sys.argv[0]).resolve()
        with (
            patch.object(
                tray.importlib.util, "find_spec", side_effect=[None, object()]
            ),
            patch.object(tray.shutil, "which", return_value="/usr/bin/uv"),
            patch.object(
                tray.subprocess,
                "run",
                return_value=SimpleNamespace(returncode=7),
            ) as run,
            patch.dict(os.environ, {}, clear=True),
        ):
            self.assertEqual(tray.run(["--interval", "45"]), 7)
        command = run.call_args.args[0]
        self.assertEqual(
            command,
            [
                "/usr/bin/uv",
                "run",
                "--no-project",
                "--python",
                ">=3.11",
                "--with",
                "pystray==0.19.5",
                "--with",
                "pillow>=10,<13",
                "python",
                str(entry),
                "tray",
                "--interval",
                "45",
            ],
        )
        self.assertEqual(
            run.call_args.kwargs["env"]["SWITCH_IT_TRAY_BOOTSTRAPPED"], "1"
        )
        self.assertFalse(run.call_args.kwargs["check"])
        self.assertIn("SWITCH_IT_TRAY_BOOTSTRAPPED", run.call_args.kwargs["env"])

    def test_missing_dependencies_fail_when_uv_is_absent_or_bootstrap_loops(self):
        for which, env in (
            (None, {}),
            ("/usr/bin/uv", {"SWITCH_IT_TRAY_BOOTSTRAPPED": "1"}),
        ):
            with (
                self.subTest(which=which, env=env),
                patch.object(tray.importlib.util, "find_spec", return_value=None),
                patch.object(tray.shutil, "which", return_value=which),
                patch.dict(os.environ, env, clear=True),
                self.assertRaisesRegex(ValueError, "Tray dependencies missing"),
            ):
                tray.run([])

    def test_valid_backend_launches_tray_with_interval(self):
        started = []

        class FakeTrayApp:
            def __init__(self, api, image, interval):
                self.api = api
                self.image = image
                self.interval = interval
                started.append(self)

            def run(self):
                self.ran = True

        pystray = SimpleNamespace(Icon=SimpleNamespace(HAS_MENU=True))
        with (
            patch.object(tray.importlib.util, "find_spec", return_value=object()),
            patch.object(tray, "_image", return_value="IMAGE"),
            patch.object(tray, "TrayApp", FakeTrayApp),
            patch.dict(sys.modules, {"pystray": pystray}),
        ):
            self.assertEqual(tray.run(["--interval", "45"]), 0)
            self.assertEqual(tray.run([]), 0)
        self.assertEqual(len(started), 2)
        self.assertIs(started[0].api, pystray)
        self.assertEqual(started[0].image, "IMAGE")
        self.assertEqual(started[0].interval, 45)
        self.assertTrue(started[0].ran)
        self.assertEqual(started[1].interval, 120)
        self.assertTrue(started[1].ran)

    def test_broken_backend_or_missing_menus_reports_clear_error(self):
        with (
            patch.object(tray.importlib.util, "find_spec", return_value=object()),
            patch.dict(sys.modules, {"pystray": None}),
            self.assertRaisesRegex(ValueError, "Tray backend unavailable"),
        ):
            tray.run([])
        pystray = SimpleNamespace(Icon=SimpleNamespace(HAS_MENU=False))
        with (
            patch.object(tray.importlib.util, "find_spec", return_value=object()),
            patch.dict(sys.modules, {"pystray": pystray}),
            self.assertRaisesRegex(ValueError, "no menus"),
        ):
            tray.run([])
