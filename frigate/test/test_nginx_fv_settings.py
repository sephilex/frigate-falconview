"""Tests for FalconView dual-UI nginx settings, template, and routing config."""

import importlib.util
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[2]
_CHECKOUT_ROOTFS = REPO_ROOT / "docker" / "main" / "rootfs"
ROOTFS_ROOT = _CHECKOUT_ROOTFS if _CHECKOUT_ROOTFS.is_dir() else Path("/")
NGINX_ROOT = ROOTFS_ROOT / "usr" / "local" / "nginx"
GET_SETTINGS_PATH = NGINX_ROOT / "get_nginx_settings.py"
FV_UI_TEMPLATE_PATH = NGINX_ROOT / "templates" / "fv_ui.gotmpl"
NGINX_CONF_PATH = NGINX_ROOT / "conf" / "nginx.conf"
NGINX_RUN_PATH = ROOTFS_ROOT / "etc" / "s6-overlay" / "s6-rc.d" / "nginx" / "run"


def _load_get_nginx_settings():
    spec = importlib.util.spec_from_file_location(
        "get_nginx_settings", GET_SETTINGS_PATH
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class TestNginxFvSettings(unittest.TestCase):
    """Validate get_nginx_settings.py, fv_ui.gotmpl, and nginx.conf."""

    def test_get_ui_default_validation(self) -> None:
        mod = _load_get_nginx_settings()

        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(mod.get_ui_default(), "fv")

        for raw, expected in [
            ("classic", "classic"),
            ("CLASSIC", "classic"),
            ("fv", "fv"),
            (" FV ", "fv"),
            ("invalid", "fv"),
            ("", "fv"),
        ]:
            with patch.dict(os.environ, {"FALCONVIEW_UI_DEFAULT": raw}):
                self.assertEqual(mod.get_ui_default(), expected)

    def test_build_nginx_settings_includes_ui_default_and_ports(self) -> None:
        mod = _load_get_nginx_settings()

        with tempfile.TemporaryDirectory() as tmpdir:
            cfg_path = os.path.join(tmpdir, "config.yml")
            with open(cfg_path, "w", encoding="utf-8") as f:
                f.write(
                    "tls:\n  enabled: false\n"
                    "networking:\n  listen:\n    internal: '127.0.0.1:5000'\n"
                    "    external: 8971\n"
                )

            with patch.dict(
                os.environ,
                {"FALCONVIEW_UI_DEFAULT": "fv", "FRIGATE_BASE_PATH": "/frigate"},
            ):
                settings = mod.build_nginx_settings(cfg_path)

        self.assertEqual(settings["ui_default"], "fv")
        self.assertEqual(settings["base_path"], "/frigate")
        self.assertFalse(settings["tls"]["enabled"])
        self.assertEqual(settings["listen"]["internal_port"], 5000)
        self.assertEqual(settings["listen"]["external_port"], 8971)

    def test_fv_ui_template_and_run_script(self) -> None:
        template = FV_UI_TEMPLATE_PATH.read_text(encoding="utf-8")
        self.assertIn("map $cookie_fv_ui $fv_ui_pref", template)
        self.assertIn(
            '{{ if eq .ui_default "fv" }}fv{{ else }}classic{{ end }}', template
        )
        self.assertIn('map "$fv_ui_pref:$uri" $fv_redirect_target', template)
        self.assertIn('"fv:/" "/";', template)
        self.assertIn('"fv:/login" "/login";', template)
        self.assertIn('"fv:/login.html" "/login";', template)
        self.assertIn('"fv:/review" "/review";', template)
        self.assertIn('"fv:/explore" "/explore";', template)

        run_script = NGINX_RUN_PATH.read_text(encoding="utf-8")
        self.assertIn("fv_ui.gotmpl", run_script)
        self.assertIn("fv_ui.conf", run_script)

    def test_nginx_conf_dual_ui_and_sub_filter_rules(self) -> None:
        conf = NGINX_CONF_PATH.read_text(encoding="utf-8")
        self.assertIn("include fv_ui.conf;", conf)
        self.assertIn("absolute_redirect off;", conf)
        self.assertIn("location = /fv {", conf)
        self.assertIn("location ^~ /fv/ {", conf)
        self.assertIn("location ^~ /fv/assets/ {", conf)
        self.assertIn("location ^~ /fv/fonts/ {", conf)
        self.assertIn("location ^~ /fv/locales/ {", conf)
        self.assertIn("location = /fv/site.webmanifest {", conf)
        self.assertIn(
            "sub_filter_types application/json application/manifest+json;",
            conf,
        )
        self.assertIn("try_files $uri $uri.html /fv/index.html;", conf)
        self.assertIn("sub_filter 'return\"/BASE_PATH/fv/\"'", conf)
        self.assertIn(
            "return 302 $http_x_ingress_path/fv$fv_redirect_target$is_args$args;",
            conf,
        )


if __name__ == "__main__":
    unittest.main()
