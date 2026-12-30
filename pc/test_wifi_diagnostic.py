import shlex

import pytest

from reconbridge_mcp.client import ReconClient, ReconError
from reconbridge_mcp.webconsole import wifi_diagnostic
from reconbridge_mcp.settings import settings


@pytest.mark.parametrize("bind,enabled,hosts,expected_loopback", [
    ("auto", "1", ["127.0.0.1"], True),
    ("127.0.0.1", "1", ["::1", "192.168.1.8"], False),
    ("127.0.0.1", "0", [], True),
    ("127.0.0.1", "1", None, True),
    ("auto", "1", None, False),
])
def test_wifi_diagnostic_reports_config_and_socket_separately(monkeypatch, bind, enabled, hosts, expected_loopback):
    monkeypatch.setattr(settings, "serial", "")
    monkeypatch.setattr(ReconClient, "list_devices", lambda self: [
        {"serial": "old", "state": "offline"}, {"serial": "phone", "state": "device"}])

    def read(self, script, timeout):
        assert self._serial == "phone"
        command, = shlex.split(script)
        if command.startswith("grep "):
            assert shlex.split(command) == ["grep", "-e", "^bind=", "-e", "^port=", "-e", "^enabled=", settings.device_conf]
            return f"port=9752\nbind={bind}\nenabled={enabled}\n"
        assert command == "ss -ltn"
        if hosts is None:
            raise ReconError("ss unavailable")
        rows = ["State Recv-Q Send-Q Local Address:Port Peer Address:Port", "LISTEN 0 4 *:8787 *:*"]
        rows.extend(f"LISTEN 0 4 [{host}]:9752 *:*" for host in hosts)
        return "\n".join(rows)

    monkeypatch.setattr(ReconClient, "_su", read)
    assert wifi_diagnostic("") == {
        "ok": True, "serial": "phone", "port": 9752, "bind": bind, "enabled": enabled == "1",
        "listeners": hosts, "loopback_only": expected_loopback,
    }


def test_wifi_diagnostic_requires_an_unambiguous_online_device(monkeypatch):
    monkeypatch.setattr(settings, "serial", "")
    monkeypatch.setattr(ReconClient, "list_devices", lambda self: [
        {"serial": "first", "state": "device"}, {"serial": "second", "state": "device"}])
    monkeypatch.setattr(ReconClient, "_su", lambda *args, **kw: pytest.fail("unexpected device read"))
    with pytest.raises(ReconError, match="多台"):
        wifi_diagnostic("")
    with pytest.raises(ReconError, match="没有可检查"):
        wifi_diagnostic("offline")
