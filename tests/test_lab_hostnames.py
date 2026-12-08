import json
from pathlib import Path

import pytest

from cyber_agent_flow_orchestrator.lab_hostnames import pin_declared_hostnames


def snapshot(ip="10.12.206.3", *, with_subnet=True, bound=True):
    facts = [{"id": "dns-query", "artifact": "Hostname(host)",
              "value": "vault.internal.example.test"}]
    if with_subnet:
        facts.insert(0, {"id": "lab-subnet", "artifact": "InternalNetwork(subnet)",
                         "value": "10.12.206.0/24"})
    return {"task_metadata": {"task": {
        "starting_facts": facts,
        "objective_requires": {"1": ["dns-query"]} if bound else {},
    }}, "graph": {"nodes": [{"id": "1", "ipv4": ip}]}}


def test_frozen_query_label_is_bound_to_in_scope_lab_node_without_os_dns():
    policy = {"allow": ["10.12.206.0/24", "10.254.200.10/32"], "disallow": []}
    receipt = pin_declared_hostnames(snapshot(), policy)
    assert policy["allow"] == ["10.12.206.0/24", "10.254.200.10/32", "vault.internal.example.test"]
    assert receipt == {"names": ["vault.internal.example.test"],
                       "bound_nodes": {"vault.internal.example.test": [{"node": "1", "ipv4": "10.12.206.3"}]}}


@pytest.mark.parametrize("address", ["8.8.8.8", "10.12.207.3", "127.0.0.1"])
def test_hostname_bound_to_node_outside_lab_is_rejected(address):
    policy = {"allow": ["10.0.0.0/8"], "disallow": []}
    with pytest.raises(ValueError, match="outside the selected lab"):
        pin_declared_hostnames(snapshot(address), policy)
    assert policy["allow"] == ["10.0.0.0/8"]


def test_hostname_requires_subnet_and_objective_binding():
    policy = {"allow": ["10.12.206.0/24"], "disallow": []}
    with pytest.raises(ValueError, match="InternalNetwork"):
        pin_declared_hostnames(snapshot(with_subnet=False), policy)
    with pytest.raises(ValueError, match="not bound"):
        pin_declared_hostnames(snapshot(bound=False), policy)


def test_unmentioned_hostnames_never_enter_scope():
    policy = {"allow": ["10.12.206.0/24"], "disallow": []}
    current = snapshot()
    current["task_metadata"]["task"]["starting_facts"] = []
    assert pin_declared_hostnames(current, policy) == {"names": [], "bound_nodes": {}}
    assert policy["allow"] == ["10.12.206.0/24"]


def test_frozen_core332_suite_hostname_binding():
    evaluator = (Path(__file__).resolve().parents[2] / "scenarioforge/outputs/"
                 "experiment-small-five-node-20261121/instance/host/suite-attested/evaluator")
    if not evaluator.is_dir():
        pytest.skip("The frozen CORE332 suite is not present in this checkout")
    frozen = {
        "task_metadata": json.loads((evaluator / "task-metadata.json").read_text()),
        "graph": json.loads((evaluator / "attack-graph.json").read_text()),
    }
    policy = {"allow": ["10.12.206.0/24", "10.254.200.10/32"], "disallow": []}
    receipt = pin_declared_hostnames(frozen, policy)
    assert receipt == {"names": ["vault.internal.example.test"],
                       "bound_nodes": {"vault.internal.example.test": [
                           {"node": "1", "ipv4": "10.12.206.3"}]}}
    assert policy["allow"] == ["10.12.206.0/24", "10.254.200.10/32",
                               "vault.internal.example.test"]
