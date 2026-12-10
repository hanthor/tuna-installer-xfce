# test_parity_report.py - Unit tests for tests/gui/parity_report.py
# SPDX-License-Identifier: GPL-3.0-or-later
#
# parity_report.py turns the GPU-less screenshot capture into the
# walkthrough JSON that tunaOS's parity matrix reads. Its screen-matching
# rule decides which screens the matrix credits, so a regression there
# silently flips matrix rows. Everything below is stdlib-only: ImageMagick
# and the network are replaced by monkeypatched stand-ins.

import json
import os
import subprocess
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "gui"))
import parity_report as pr  # noqa: E402


def page(name, text, **extra):
    d = {"name": name, "text": text, "png": f"{name}.png", "rendered": True}
    d.update(extra)
    return d


class TestMatchScreens:
    def test_no_pages_reaches_nothing(self):
        reached, detail = pr.match_screens([])
        assert not any(reached.values())
        assert set(reached) == {s["id"] for s in pr.SCREENS}
        assert detail["welcome"]["on_pages"] == []

    def test_first_page_may_be_credited_as_welcome(self):
        reached, detail = pr.match_screens([page("p0", "Welcome aboard")])
        assert reached["welcome"] is True
        assert detail["welcome"]["on_pages"] == ["p0"]
        assert detail["welcome"]["matched_keywords"] == ["welcome"]

    def test_first_page_never_credits_later_screens(self):
        # A welcome page describing the flow must not manufacture rows.
        text = "Welcome. You will select a disk, then see the summary."
        reached, _ = pr.match_screens([page("p0", text)])
        assert reached["welcome"] is True
        for sid in ("disk", "encryption", "summary", "install", "done"):
            assert reached[sid] is False, sid

    def test_later_page_is_credited(self):
        pages = [page("p0", "Welcome"), page("p1", "Where should X be installed?")]
        reached, detail = pr.match_screens(pages)
        assert reached["disk"] is True
        assert detail["disk"]["on_pages"] == ["p1"]
        assert detail["disk"]["matched_keywords"] == ["be installed"]

    def test_matching_is_case_insensitive(self):
        reached, _ = pr.match_screens([page("p0", ""), page("p1", "READY TO INSTALL")])
        assert reached["summary"] is True

    def test_missing_or_none_text_is_tolerated(self):
        pages = [{"name": "p0"}, {"name": "p1", "text": None}]
        reached, _ = pr.match_screens(pages)
        assert not any(reached.values())

    def test_bare_encrypt_label_is_not_the_encryption_screen(self):
        # The summary page's "Encryption: None" field must not count.
        pages = [page("p0", "hi"), page("p1", "Encryption: None")]
        reached, _ = pr.match_screens(pages)
        assert reached["encryption"] is False

    def test_login_greeter_restart_is_not_done(self):
        pages = [page("p0", "x"), page("p1", "Restart  Power Off  Suspend")]
        reached, _ = pr.match_screens(pages)
        assert reached["done"] is False

    def test_page_can_satisfy_several_screens_and_lists_sorted_keywords(self):
        pages = [page("p0", "x"),
                 page("p1", "Summary: ready to install, about to install")]
        _, detail = pr.match_screens(pages)
        assert detail["summary"]["matched_keywords"] == [
            "about to install", "ready to install", "summary"]

    def test_required_flags_follow_the_contract(self):
        _, detail = pr.match_screens([])
        assert {k for k, v in detail.items() if v["required"]} == {
            "welcome", "disk", "summary"}


class TestSpecShape:
    def test_ids_unique_and_keywords_non_empty(self):
        ids = [s["id"] for s in pr.SCREENS]
        assert len(ids) == len(set(ids))
        assert all(s["keywords"] for s in pr.SCREENS)

    def test_welcome_is_first(self):
        # match_screens skips page 0 for every screen but index 0.
        assert pr.SCREENS[0]["id"] == "welcome"


class FakeProc:
    def __init__(self, stderr=""):
        self.stderr = stderr


class TestChangedPixels:
    def test_parses_ae_count_from_stderr(self, monkeypatch):
        seen = {}

        def run(cmd, **kw):
            seen["cmd"] = cmd
            return FakeProc("1234")

        monkeypatch.setattr(pr.subprocess, "run", run)
        assert pr.changed_pixels("a.png", "b.png") == 1234
        assert seen["cmd"][0] == "compare"
        assert seen["cmd"][-3:] == ["a.png", "b.png", "null:"]

    def test_none_when_imagemagick_missing(self, monkeypatch):
        def run(cmd, **kw):
            raise FileNotFoundError

        monkeypatch.setattr(pr.subprocess, "run", run)
        assert pr.changed_pixels("a.png", "b.png") is None

    def test_zero_when_output_has_no_number(self, monkeypatch):
        monkeypatch.setattr(pr.subprocess, "run", lambda *a, **k: FakeProc(""))
        assert pr.changed_pixels("a.png", "b.png") == 0

    def test_zero_when_stderr_is_none(self, monkeypatch):
        monkeypatch.setattr(pr.subprocess, "run", lambda *a, **k: FakeProc(None))
        assert pr.changed_pixels("a.png", "b.png") == 0


def upstream_yaml(screens):
    lines = ["screens:"]
    for sid, kws in screens:
        lines.append(f"  - id: {sid}  # comment")
        lines.append("    keywords: [" + ", ".join(f'"{k}"' for k in kws) + "]")
    return "\n".join(lines) + "\n"


class FakeResp:
    def __init__(self, text):
        self._b = text.encode()

    def read(self):
        return self._b

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def serve(monkeypatch, text):
    import urllib.request
    monkeypatch.setattr(urllib.request, "urlopen",
                        lambda url, timeout=None: FakeResp(text))


def ours_as_screens():
    return [(s["id"], s["keywords"]) for s in pr.SCREENS]


class TestVerifySpec:
    def test_none_when_offline(self, monkeypatch):
        import urllib.request

        def boom(*a, **k):
            raise OSError("no network")

        monkeypatch.setattr(urllib.request, "urlopen", boom)
        assert pr.verify_spec_matches_upstream() is None

    def test_none_when_unparseable(self, monkeypatch):
        serve(monkeypatch, "nothing to see here\n")
        assert pr.verify_spec_matches_upstream() is None

    def test_identical_copy_has_no_diffs(self, monkeypatch):
        serve(monkeypatch, upstream_yaml(ours_as_screens()))
        assert pr.verify_spec_matches_upstream() == []

    def test_keyword_order_and_case_do_not_matter(self, monkeypatch):
        flipped = [(sid, [k.upper() for k in reversed(kws)])
                   for sid, kws in ours_as_screens()]
        serve(monkeypatch, upstream_yaml(flipped))
        assert pr.verify_spec_matches_upstream() == []

    def test_changed_keywords_reported(self, monkeypatch):
        screens = ours_as_screens()
        screens[1] = (screens[1][0], screens[1][1] + ["extra"])
        serve(monkeypatch, upstream_yaml(screens))
        assert pr.verify_spec_matches_upstream() == [
            f"'{screens[1][0]}' keywords differ from upstream"]

    def test_extra_upstream_screen_reported(self, monkeypatch):
        serve(monkeypatch, upstream_yaml(ours_as_screens() + [("novel", ["x"])]))
        assert pr.verify_spec_matches_upstream() == [
            "upstream has screen 'novel', this copy does not"]

    def test_screen_missing_upstream_reported(self, monkeypatch):
        serve(monkeypatch, upstream_yaml(ours_as_screens()[1:]))
        assert pr.verify_spec_matches_upstream() == [
            "this copy has screen 'welcome', upstream does not"]

    def test_multiline_keyword_list_is_joined(self, monkeypatch):
        text = ["screens:"]
        for sid, kws in ours_as_screens():
            text.append(f"  - id: {sid}")
            text.append("    keywords: [")
            text.extend(f'      "{k}",' for k in kws)
            text.append("    ]")
        serve(monkeypatch, "\n".join(text) + "\n")
        assert pr.verify_spec_matches_upstream() == []


def make_pages(n, rendered=True):
    return [page(f"p{i}", "Welcome" if i == 0 else "", rendered=rendered,
                 colours=3, flat=False, ink=0.5, stddev=0.1, extra="dropped")
            for i in range(n)]


class TestWriteReport:
    @pytest.fixture(autouse=True)
    def offline(self, monkeypatch):
        monkeypatch.setattr(pr, "verify_spec_matches_upstream", lambda *a, **k: None)

    def read(self, path):
        with open(path) as fh:
            return json.load(fh)

    def test_writes_file_named_for_flavor(self, tmp_path, monkeypatch):
        monkeypatch.setattr(pr, "changed_pixels", lambda a, b: 1000)
        path, summary = pr.write_report(str(tmp_path), "xfce", make_pages(2), "h")
        assert path == str(tmp_path / "walkthrough-xfce.json")
        assert self.read(path) == summary

    def test_counts_advanced_transitions_and_visual_states(self, tmp_path, monkeypatch):
        diffs = iter([pr.DIFF_PIXELS + 1, pr.DIFF_PIXELS, pr.DIFF_PIXELS + 10])
        monkeypatch.setattr(pr, "changed_pixels", lambda a, b: next(diffs))
        _, s = pr.write_report(str(tmp_path), "xfce", make_pages(4), "h")
        # threshold is strict: exactly DIFF_PIXELS does not count
        assert s["advanced_transitions"] == 2
        assert s["visual_states"] == 3
        assert s["transition_pixels"] == [501, 500, 510]
        assert s["frames"] == 4

    def test_identical_frames_are_one_visual_state(self, tmp_path, monkeypatch):
        monkeypatch.setattr(pr, "changed_pixels", lambda a, b: 0)
        _, s = pr.write_report(str(tmp_path), "xfce", make_pages(3), "h")
        assert s["advanced_transitions"] == 0
        assert s["visual_states"] == 1

    def test_missing_imagemagick_degrades_to_null(self, tmp_path, monkeypatch):
        monkeypatch.setattr(pr, "changed_pixels", lambda a, b: None)
        _, s = pr.write_report(str(tmp_path), "xfce", make_pages(3), "h")
        assert s["advanced_transitions"] is None
        assert s["visual_states"] is None
        assert s["transition_pixels"] == [None, None]

    def test_single_page_has_no_transitions(self, tmp_path, monkeypatch):
        monkeypatch.setattr(pr, "changed_pixels", lambda a, b: 1 / 0)
        _, s = pr.write_report(str(tmp_path), "xfce", make_pages(1), "h")
        assert s["transition_pixels"] == []
        assert s["advanced_transitions"] is None
        assert s["visual_states"] is None

    def test_rendered_frames_counts_only_rendered(self, tmp_path, monkeypatch):
        monkeypatch.setattr(pr, "changed_pixels", lambda a, b: 0)
        pages = make_pages(3)
        pages[1]["rendered"] = False
        _, s = pr.write_report(str(tmp_path), "xfce", pages, "h")
        assert s["rendered_frames"] == 2

    def test_contract_fields_are_honest(self, tmp_path, monkeypatch):
        monkeypatch.setattr(pr, "changed_pixels", lambda a, b: 0)
        _, s = pr.write_report(str(tmp_path), "xfce", make_pages(2), "harness-x")
        assert s["activation_key"] is None
        assert s["ocr"] is False
        assert s["text_source"] == "widget-tree"
        assert s["harness"] == "harness-x"
        assert s["screens"]["welcome"] is True

    def test_pages_keep_only_known_keys(self, tmp_path, monkeypatch):
        monkeypatch.setattr(pr, "changed_pixels", lambda a, b: 0)
        _, s = pr.write_report(str(tmp_path), "xfce", make_pages(1), "h")
        assert set(s["pages"][0]) == {
            "name", "png", "rendered", "colours", "flat", "ink", "stddev"}

    def test_missing_required_screens_noted_on_stderr_not_fatal(
            self, tmp_path, monkeypatch, capsys):
        monkeypatch.setattr(pr, "changed_pixels", lambda a, b: 0)
        pr.write_report(str(tmp_path), "xfce", make_pages(2), "h")
        err = capsys.readouterr().err
        assert "required screen(s) not detected: disk, summary" in err

    def test_no_note_when_all_required_reached(self, tmp_path, monkeypatch, capsys):
        monkeypatch.setattr(pr, "changed_pixels", lambda a, b: 0)
        pages = [page("p0", "Welcome"), page("p1", "select a disk"),
                 page("p2", "summary")]
        for p in pages:
            p.update(rendered=True)
        pr.write_report(str(tmp_path), "xfce", pages, "h")
        assert "not detected" not in capsys.readouterr().err

    def test_drift_is_recorded_and_warned(self, tmp_path, monkeypatch, capsys):
        monkeypatch.setattr(pr, "changed_pixels", lambda a, b: 0)
        monkeypatch.setattr(pr, "verify_spec_matches_upstream",
                            lambda *a, **k: ["'disk' keywords differ from upstream"])
        _, s = pr.write_report(str(tmp_path), "xfce", make_pages(2), "h")
        assert s["spec_drift"] == ["'disk' keywords differ from upstream"]
        err = capsys.readouterr().err
        assert "WARNING: screen spec has drifted" in err
        assert "'disk' keywords differ" in err
