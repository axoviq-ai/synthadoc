from typer.testing import CliRunner
from unittest.mock import patch, MagicMock
import pytest

runner = CliRunner()

def test_stop_single_wiki_calls_shutdown():
    from synthadoc.cli.main import app
    with patch("synthadoc.cli.stop._stop_wiki", return_value=True) as mock_stop:
        result = runner.invoke(app, ["stop", "-w", "finance-wiki"])
    mock_stop.assert_called_once_with("finance-wiki")
    assert result.exit_code == 0

def test_stop_all_stops_running_wikis():
    from synthadoc.cli.main import app
    registry = {
        "finance": {"port": 7070, "path": "/x"},
        "legal":   {"port": 7071, "path": "/y"},
    }
    with patch("synthadoc.cli.stop.read_registry_all", return_value=registry):
        with patch("synthadoc.cli.stop._stop_wiki", return_value=True) as mock_stop:
            result = runner.invoke(app, ["stop", "--all"])
    assert mock_stop.call_count == 2

def test_stop_no_args_no_wiki_errors():
    from synthadoc.cli.main import app
    import typer
    with patch("synthadoc.cli.stop.read_registry_all", return_value={}):
        with patch("synthadoc.cli._wiki.resolve_wiki", side_effect=typer.Exit(1)):
            result = runner.invoke(app, ["stop"])
    assert result.exit_code != 0 or "specify" in result.output.lower() or "error" in result.output.lower()


def test_stop_wiki_shutdown_endpoint_success(tmp_path):
    """_stop_wiki uses POST /shutdown when server responds with 200."""
    from synthadoc.cli.stop import _stop_wiki
    pid_file = tmp_path / ".synthadoc" / "server.pid"
    pid_file.parent.mkdir(parents=True)
    config_path = tmp_path / ".synthadoc" / "config.toml"
    config_path.write_text("[server]\nport = 7099\n")

    mock_cfg = MagicMock()
    mock_cfg.server.port = 7099
    mock_resp = MagicMock()
    mock_resp.status_code = 200

    with patch("synthadoc.cli.stop.resolve_wiki_path", return_value=tmp_path):
        with patch("synthadoc.config.load_config", return_value=mock_cfg):
            with patch("synthadoc.cli.stop.httpx.post", return_value=mock_resp):
                result = _stop_wiki("finance-wiki")
    assert result is True


def test_stop_wiki_pid_kill_windows_errors(tmp_path):
    """_stop_wiki silently handles OSError and PermissionError from os.kill on Windows."""
    import os, signal
    from synthadoc.cli.stop import _stop_wiki
    pid_file = tmp_path / ".synthadoc" / "server.pid"
    pid_file.parent.mkdir(parents=True)
    pid_file.write_text("99999")
    config_path = tmp_path / ".synthadoc" / "config.toml"

    with patch("synthadoc.cli.stop.resolve_wiki_path", return_value=tmp_path):
        with patch("synthadoc.cli.stop.httpx.post", side_effect=Exception("refused")):
            with patch("os.kill", side_effect=PermissionError("access denied")):
                result = _stop_wiki("finance-wiki")
    # Should not raise; pid file may be removed
    assert result is False or result is True  # either outcome is acceptable — no crash


def test_stop_wiki_pid_oserror(tmp_path):
    """_stop_wiki handles OSError (e.g. no such process on Windows) gracefully."""
    from synthadoc.cli.stop import _stop_wiki
    pid_file = tmp_path / ".synthadoc" / "server.pid"
    pid_file.parent.mkdir(parents=True)
    pid_file.write_text("99999")

    with patch("synthadoc.cli.stop.resolve_wiki_path", return_value=tmp_path):
        with patch("synthadoc.cli.stop.httpx.post", side_effect=Exception("refused")):
            with patch("os.kill", side_effect=OSError("no such process")):
                result = _stop_wiki("finance-wiki")
    assert result is False or result is True  # no crash


@pytest.mark.parametrize("status_code,detail", [
    (401, "Authentication required"), (503, "Authentication unavailable")])
def test_stop_does_not_call_a_server_that_refused_it_not_running(tmp_path, capsys, status_code,
                                                                  detail):
    """With authentication on, /shutdown is refused and a foreground server has no PID file."""
    from synthadoc.cli.stop import _stop_wiki
    (tmp_path / ".synthadoc").mkdir()
    (tmp_path / ".synthadoc" / "config.toml").write_text(
        '[agents]\ndefault = { provider = "gemini", model = "m" }\n')
    with patch("synthadoc.cli.stop.resolve_wiki_path", return_value=tmp_path), \
         patch("synthadoc.cli.stop.httpx.post", return_value=MagicMock(
             status_code=status_code, json=MagicMock(return_value={"detail": detail}))):
        assert _stop_wiki("finance-wiki") is False
    out = capsys.readouterr().out
    assert "not running" not in out
    assert "refused" in out and "Ctrl+C" in out


@pytest.mark.parametrize("body", [{"detail": "Unauthorized"}, ["x"], ValueError("not json")])
def test_stop_does_not_take_another_service_on_the_port_for_a_refusal(tmp_path, capsys, body):
    from synthadoc.cli.stop import _stop_wiki
    (tmp_path / ".synthadoc").mkdir()
    (tmp_path / ".synthadoc" / "config.toml").write_text(
        '[agents]\ndefault = { provider = "gemini", model = "m" }\n')
    reply = MagicMock(status_code=401)
    reply.json = MagicMock(side_effect=body) if isinstance(body, Exception) else MagicMock(
        return_value=body)
    with patch("synthadoc.cli.stop.resolve_wiki_path", return_value=tmp_path), \
         patch("synthadoc.cli.stop.httpx.post", return_value=reply):
        assert _stop_wiki("finance-wiki") is False
    assert "not running" in capsys.readouterr().out
