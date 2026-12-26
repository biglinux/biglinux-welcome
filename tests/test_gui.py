"""GUI-level tests: widgets are built (never shown) and driven directly.

Skipped automatically when no display is available."""

import sys
import unittest
from pathlib import Path
from unittest.mock import patch

APP_DIR = (
    Path(__file__).resolve().parent.parent / "usr" / "share" / "biglinux" / "welcome"
)
sys.path.insert(0, str(APP_DIR))

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Gdk", "4.0")
from gi.repository import Adw, Gdk, GLib, Gtk

# Gtk.init_check() can succeed without any display (e.g. in CI containers)
HAS_DISPLAY = Gtk.init_check() and Gdk.Display.get_default() is not None
if HAS_DISPLAY:
    Adw.init()

import install_backend
from install_backend import Failure, InstallJob, InstallManager, JobState


class FakeJob(InstallJob):
    """Job that emits a scripted run without touching the system."""

    def __init__(self, result=JobState.SUCCEEDED, failure=Failure.NONE):
        super().__init__("Fake")
        self.result = (result, failure)

    def _run(self):
        self._progress(0.2, "Downloading packages…")
        self._log("downloading...")
        self._set_cancellable(False)
        self._progress(0.85, "Installing…")
        return self.result


def run_until_finished(job, timeout=10):
    loop = GLib.MainLoop()
    job.connect("finished", lambda _j: GLib.idle_add(loop.quit))
    GLib.timeout_add_seconds(timeout, loop.quit)
    assert InstallManager.get_default().start(job)
    loop.run()


@unittest.skipUnless(HAS_DISPLAY, "no display")
class TestInstallPanel(unittest.TestCase):
    def tearDown(self):
        InstallManager._default = None

    def test_binding_replays_log_and_shows_success(self):
        from widgets import InstallPanel

        job = FakeJob()
        run_until_finished(job)
        panel = InstallPanel("BigCam", "applications/firefox.svg")
        panel.bind_job(job)
        buffer = panel._log_buffer
        text = buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), False)
        self.assertIn("downloading...", text)
        self.assertEqual(panel._title.get_label(), "BigCam installed successfully!")
        self.assertTrue(panel._done_btn.get_visible())

    def test_error_state(self):
        from widgets import InstallPanel

        job = FakeJob(JobState.FAILED, Failure.DISK_SPACE)
        run_until_finished(job)
        panel = InstallPanel("BigCam", None)
        panel.bind_job(job)
        self.assertEqual(
            panel._subtitle.get_label(),
            install_backend.failure_message(Failure.DISK_SPACE),
        )
        self.assertTrue(panel._revealer.get_reveal_child())


@unittest.skipUnless(HAS_DISPLAY, "no display")
class TestAnimatedLogo(unittest.TestCase):
    def test_follows_the_animation_setting(self):
        from gi.repository import Gsk
        from widgets import AnimatedLogo

        settings = Gtk.Settings.get_default()
        enabled = settings.get_property("gtk-enable-animations")
        self.addCleanup(settings.set_property, "gtk-enable-animations", enabled)
        win = Gtk.Window()
        self.addCleanup(win.destroy)
        logo = AnimatedLogo(Gtk.Image())
        win.set_child(logo)
        with patch.object(Gtk.Window, "is_active", return_value=True):
            settings.set_property("gtk-enable-animations", True)
            win.present()
            context = GLib.MainContext.default()
            while not logo.get_mapped():
                context.iteration(True)
            if isinstance(win.get_renderer(), Gsk.CairoRenderer):
                self.skipTest("the logo stays static under the Cairo renderer")
            self.assertIsNotNone(logo.timer_id)
            settings.set_property("gtk-enable-animations", False)
            self.assertIsNone(logo.timer_id)
            settings.set_property("gtk-enable-animations", True)
            self.assertIsNotNone(logo.timer_id)


@unittest.skipUnless(HAS_DISPLAY, "no display")
class TestWindow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from gi.repository import Gio

        cls.app = Adw.Application(
            application_id="org.biglinux.welcome.tests",
            flags=Gio.ApplicationFlags.NON_UNIQUE,
        )
        cls.app.register(None)

    def setUp(self):
        from window import WelcomeWindow

        with patch("window.WelcomeWindow._is_startup_enabled", return_value=True):
            self.win = WelcomeWindow(self.app)
        # GTK on Wayland crashes destroying a never-realized application
        # window; the real app always presents it first
        self.win.realize()

    def tearDown(self):
        self.win.destroy()
        InstallManager._default = None

    def test_all_pages_built_in_order(self):
        titles = [p["title"] for p in self.win.pages_data]
        self.assertEqual(len(self.win.page_widgets), len(titles) + 1)
        self.assertNotIn("Applications to Install", titles)

    def test_pages_are_built_on_demand(self):
        # Only the visible page exists after startup
        self.assertIsNotNone(self.win.page_widgets[0])
        self.assertTrue(all(p is None for p in self.win.page_widgets[2:]))
        self.win._prepare_next_page()
        self.assertIsNotNone(self.win.page_widgets[1])
        self.assertIs(self.win._page(1), self.win.page_widgets[1])

    def test_navigation_through_every_page(self):
        total = len(self.win.page_widgets)
        for expected in range(1, total):
            self.win._on_next(None)
            self.assertEqual(self.win.current_page, expected)
            self.assertIs(
                self.win.stack.get_visible_child(), self.win.page_widgets[expected]
            )
        self.assertEqual(self.win.next_btn.get_child().get_label(), "Get Started")
        for expected in range(total - 2, -1, -1):
            self.win._on_back(None)
            self.assertEqual(self.win.current_page, expected)
        self.assertFalse(self.win.back_btn.get_visible())

    def test_navigation_blocked_while_disabled(self):
        self.win._set_nav_sensitive(False)
        self.win._on_next(None)
        self.assertEqual(self.win.current_page, 0)
        self.win._set_nav_sensitive(True)

    def _open_pamac_for(self, label, package):
        shown = {}

        def fake_alert(_window, _title, _body, _responses, on_response):
            shown["on_response"] = on_response

        with (
            patch("window.command_available", return_value=True),
            patch("window.show_alert", fake_alert),
            patch("window.launch_command") as launch,
        ):
            self.win._explain_unavailable_browser(label, package)
            shown["on_response"]("store")
        return launch

    def test_pamac_opens_the_package_page(self):
        launch = self._open_pamac_for("Firefox", "firefox")
        launch.assert_called_once_with("pamac-manager --details 'firefox'", self.win)

    def test_pamac_opens_to_enable_the_aur(self):
        launch = self._open_pamac_for("Chrome", "google-chrome")
        launch.assert_called_once_with("pamac-manager", self.win)

    def _select_missing_browser(self, package, pamac):
        self.win._page(2)  # pages are built when first shown
        card = next(
            c for c in self.win.browser_cards if c.browser["package"] == package
        )
        card.available = True
        with (
            patch.object(card, "_check_installed", return_value=False),
            patch("window.aur_install_available", return_value=pamac),
            patch("window.pamac_install_available", return_value=pamac),
            patch("window.request_pamac_install") as through_pamac,
            patch("window.request_install") as own,
        ):
            self.win._on_browser_select(card)
        card.set_loading(False)
        return through_pamac, own

    def test_browsers_are_installed_through_pamac(self):
        for package in ("google-chrome", "firefox"):
            through_pamac, own = self._select_missing_browser(package, True)
            own.assert_not_called()
            self.assertEqual(through_pamac.call_args.args[1].package, package)

    def test_browser_without_pamac_uses_the_built_in_installer(self):
        through_pamac, own = self._select_missing_browser("firefox", False)
        through_pamac.assert_not_called()
        own.assert_called_once()

    def test_click_reads_aur_setting_again(self):
        self.win._page(2)
        card = next(
            c for c in self.win.browser_cards if c.browser["package"] == "google-chrome"
        )
        for enabled in (True, False):
            card.set_available(not enabled)  # as the page last read it
            with (
                self.subTest(enabled=enabled),
                patch.object(card, "_check_installed", return_value=False),
                patch("install_backend.is_aur_enabled", return_value=enabled),
                patch("install_backend.shutil.which", return_value="/usr/bin/x"),
                patch("window.show_alert") as explained,
                patch("window.request_pamac_install") as through_pamac,
                patch("window.request_install") as own,
            ):
                card.emit("clicked")
                self.assertEqual(explained.called, not enabled)
                self.assertEqual(through_pamac.called, enabled)
                own.assert_not_called()

    def _browsers_installed(self, *packages):
        """Apply browser states as if only packages were installed."""
        self.win._page(2)
        cards = self.win.browser_cards
        for card in cards:
            installed = card.browser["package"] in packages
            patcher = patch.object(card, "_check_installed", return_value=installed)
            patcher.start()
            self.addCleanup(patcher.stop)
        exists = {
            v["check"]
            for card in cards
            if card.browser["package"] in packages
            for v in card.browser["variants"][:1]
        }
        with patch("window.os.path.exists", side_effect=lambda p: p in exists):
            self.win._apply_browser_states(
                "", set(), {card: card.browser["package"] for card in cards}
            )
        return {card.browser["package"]: card for card in cards}

    def test_only_browser_cannot_be_removed(self):
        cards = self._browsers_installed("firefox")
        self.assertFalse(any(c.remove_button.get_visible() for c in cards.values()))
        with patch("window.request_pamac_remove") as remove:
            self.win._on_browser_remove(cards["firefox"])
        remove.assert_not_called()

    def test_each_of_two_browsers_can_be_removed(self):
        cards = self._browsers_installed("firefox", "chromium")
        self.assertEqual(
            {p for p, c in cards.items() if c.remove_button.get_visible()},
            {"firefox", "chromium"},
        )
        with patch("window.request_pamac_remove") as remove:
            cards["chromium"].remove_button.emit("clicked")
        self.assertEqual(remove.call_args.args[1].package, "chromium")

    def test_header_has_about_menu(self):
        self.app.activate_action("about", None)  # must not raise without startup
        self.assertIsNotNone(self.win.get_content())

    def test_close_is_confirmed_while_installing(self):
        manager = InstallManager.get_default()
        with (
            patch.object(InstallManager, "busy", new=True),
            patch("window.show_alert") as alert,
        ):
            self.assertTrue(self.win._on_close_request(self.win))
            alert.assert_called_once()
        self.assertFalse(manager.busy)
        self.assertFalse(self.win._on_close_request(self.win))


if __name__ == "__main__":
    unittest.main()


@unittest.skipUnless(HAS_DISPLAY, "no display")
class TestApplication(unittest.TestCase):
    def test_single_window_and_about(self):
        from app import BigLinuxWelcomeApp
        from gi.repository import Gio

        app = BigLinuxWelcomeApp()
        app.set_flags(Gio.ApplicationFlags.NON_UNIQUE)
        seen = {}

        def on_activate(a):
            if "first" not in seen:
                seen["first"] = a.win
                GLib.idle_add(lambda: a.activate() or False)  # second launch
            else:
                seen["windows"] = len(a.get_windows())
                seen["same"] = a.win is seen["first"]
                a.activate_action("about", None)
                GLib.timeout_add(300, lambda: a.quit() or False)

        app.connect_after("activate", on_activate)
        with patch("window.WelcomeWindow._is_startup_enabled", return_value=True):
            app.run([])
        self.assertEqual(seen.get("windows"), 1)
        self.assertTrue(seen.get("same"))

    def test_failed_window_quits(self):
        """Guards: regression: a window that failed to build kept the app running unseen."""
        from app import BigLinuxWelcomeApp
        from gi.repository import Gio

        app = BigLinuxWelcomeApp()
        app.set_flags(Gio.ApplicationFlags.NON_UNIQUE)
        lingered = []

        def give_up():
            lingered.append(True)
            app.quit()
            return GLib.SOURCE_REMOVE

        timeout = GLib.timeout_add_seconds(5, give_up)
        with patch(
            "window.WelcomeWindow._build_ui",
            side_effect=RuntimeError("page build failed"),
        ):
            app.run([])
        if not lingered:
            GLib.source_remove(timeout)
        self.assertEqual(lingered, [])
        self.assertEqual(app.get_windows(), [])
        self.assertTrue(app.window_failed)


@unittest.skipUnless(HAS_DISPLAY, "no display")
class TestActionCardDesktopEntry(unittest.TestCase):
    def test_takes_menu_name_and_icon(self):
        from gi.repository import GioUnix
        from widgets import ActionCard

        desktop_id = "org.manjaro.pamac.manager.desktop"
        try:
            app_info = GioUnix.DesktopAppInfo.new(desktop_id)
        except TypeError:
            self.skipTest("Pamac is not installed")
        card = ActionCard({"label": "Pamac", "desktop": desktop_id, "type": "app"})
        self.assertEqual(card.label_text, app_info.get_name())
        image = card.get_child().get_first_child().get_child().get_first_child()
        self.assertTrue(image.get_gicon().equal(app_info.get_icon()))

    def test_missing_entry_keeps_label(self):
        from widgets import ActionCard

        card = ActionCard(
            {"label": "Pamac", "desktop": "no-such-app.desktop", "type": "app"}
        )
        self.assertEqual(card.label_text, "Pamac")
