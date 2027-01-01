from __future__ import annotations

import configparser
import shlex
from pathlib import Path

UNIT = Path(__file__).resolve().parents[1] / "dot_config/systemd/user/port-fwd-prometheus.service"


def test_port_fwd_prometheus_pins_prod_context_on_loopback():
    parser = configparser.ConfigParser(interpolation=None)
    parser.optionxform = str
    parser.read(UNIT, encoding="utf-8")

    argv = shlex.split(parser["Service"]["ExecStart"])
    assert argv[0] == "/usr/bin/kubectl"
    assert not any(arg.startswith("--kubeconfig") for arg in argv)
    assert "--context=prod" in argv
    assert "--address=127.0.0.1" in argv
    assert argv[-1] == "9092:9090"
