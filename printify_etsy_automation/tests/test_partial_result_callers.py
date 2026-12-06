"""CLI and web UI must report partial publish results honestly."""

import argparse
from pathlib import Path

import pytest

from printify_etsy_automation import app as app_module
from printify_etsy_automation import cli

OK = {"product_type": "tshirt", "status": "publishing", "product_id": "p1",
      "title": "T", "mockups": []}
FAIL = {"product_type": "mug", "status": "error", "step": "create",
        "message": "Creating product failed: boom <b>"}
HALF = {"product_type": "tote", "status": "error", "step": "publish",
        "product_id": "p9", "message": "publishing failed: boom"}


def _args():
    return argparse.Namespace(
        image="x.png", product=["tshirt", "mug"], title="T", description="",
        tags="", price=None, colors="", sizes="", no_publish=False, seo=False,
        seo_hint="", no_upcharge=False, remove_bg=False, auto_crop=False,
        collection="", ab_titles=0,
    )


class TestCli:
    def test_exits_non_zero_and_prints_failures(self, monkeypatch, capsys):
        monkeypatch.setattr(cli, "publish_design", lambda **kw: [OK, FAIL, HALF])
        with pytest.raises(SystemExit) as exc:
            cli.cmd_publish(_args())
        assert exc.value.code == 1
        out = capsys.readouterr().out
        assert "Creating product failed: boom" in out
        assert "publishing failed: boom" in out
        assert "p9" in out
        assert "p1" in out  # the successful product is still shown
        assert "2 of 3" in out

    def test_all_success_returns_normally(self, monkeypatch, capsys):
        monkeypatch.setattr(cli, "publish_design", lambda **kw: [OK])
        cli.cmd_publish(_args())
        assert "FAILED" not in capsys.readouterr().out


class TestWeb:
    def _post(self, monkeypatch, results):
        from fastapi.testclient import TestClient

        monkeypatch.setattr(app_module, "publish_design", lambda **kw: results)
        client = TestClient(app_module.app)
        return client.post(
            "/publish",
            files={"image": ("d.png", b"x", "image/png")},
            data={"product_types": "tshirt,mug"},
        )

    def test_partial_failure_returns_results_with_false_flag(self, monkeypatch):
        resp = self._post(monkeypatch, [OK, FAIL])
        body = resp.json()
        assert body["success"] is False
        assert body["results"] == [OK, FAIL]
        assert "1 of 2" in body["error"]

    def test_all_success_flag_true(self, monkeypatch):
        body = self._post(monkeypatch, [OK]).json()
        assert body == {"success": True, "results": [OK]}

    def test_page_does_not_show_success_banner_unconditionally(self):
        html = (
            Path(app_module.__file__).parent / "templates" / "index.html"
        ).read_text(encoding="utf-8")
        banner = "Products created successfully!"
        assert html.count(banner) == 1
        line = next(l for l in html.splitlines() if banner in l)
        # The banner is one branch of a conditional on the overall flag,
        # and per-product results are rendered even when success is false.
        assert line.strip().startswith("?")
        assert "const allOk = data.success === true && failedCount === 0;" in html
        assert "if (data.success) {" not in html
        assert "showStatus(allOk ? 'success' : 'error', html);" in html
