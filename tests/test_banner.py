import io

from localmend import banner


class Tty(io.StringIO):
    encoding = "utf-8"

    def isatty(self):
        return True


def wide(monkeypatch, cols=120):
    import os
    monkeypatch.setattr(banner.shutil, "get_terminal_size", lambda fallback=(0, 0): os.terminal_size((cols, 30)))
    monkeypatch.setattr(banner, "_enable_vt", lambda stream: True)
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.delenv("TERM", raising=False)


def test_shown_on_a_wide_terminal(monkeypatch):
    wide(monkeypatch)
    t = banner.text("1.2.3", Tty())
    assert t and "██╗" in t and "v1.2.3" in t and banner.COLOR in t


def test_skipped_when_not_a_terminal_or_asked(monkeypatch):
    wide(monkeypatch)
    assert banner.text("1", io.StringIO()) is None                 # piped / redirected
    monkeypatch.setenv("NO_COLOR", "1")
    assert banner.text("1", Tty()) is None


def test_skipped_on_narrow_window_and_old_encodings(monkeypatch):
    wide(monkeypatch, cols=60)
    assert banner.text("1", Tty()) is None
    wide(monkeypatch)
    t = Tty()
    t.encoding = "ascii"
    assert banner.text("1", t) is None


def test_serve_quiet_and_doctor_never_show_it(monkeypatch, tmp_path, capsys):
    import localmend.cli as cli
    shown = []
    monkeypatch.setattr(banner, "show", lambda v, stream=None: shown.append(v))
    monkeypatch.setattr(cli, "port_in_use", lambda h, p: False)
    import uvicorn
    monkeypatch.setattr(uvicorn, "run", lambda app, **kw: None)
    cli.main(["serve", "--quiet", "--trace", str(tmp_path / "t.jsonl")])
    assert shown == []
    cli.main(["serve", "--trace", str(tmp_path / "t.jsonl")])
    assert len(shown) == 1
    p = tmp_path / "d.jsonl"
    p.write_text("", encoding="utf-8")
    cli.main(["doctor", str(p)])
    assert len(shown) == 1


def test_bare_command_prints_help(capsys):
    import localmend.cli as cli
    cli.main([])
    assert "serve" in capsys.readouterr().out
