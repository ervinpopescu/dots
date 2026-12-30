from __future__ import annotations

import configparser
import shlex
from pathlib import Path

UNIT = Path(__file__).resolve().parents[1] / "dot_config/systemd/user/port-fwd-prometheus.service"


def test_port_fwd_prometheus_uses_standalone_k3s_kubeconfig():
    parser = configparser.ConfigParser(interpolation=None)
    parser.optionxform = str
    parser.read(UNIT, encoding="utf-8")

    argv = shlex.split(parser["Service"]["ExecStart"])
    assert argv[0] == "/usr/bin/kubectl"
    assert "--kubeconfig=%h/.kube/k3s-prod.yaml" in argv
    assert "--context=k3s-prod" in argv
