"""Pin ScenarioForge-declared service labels to frozen in-scope lab nodes."""

from __future__ import annotations

import ipaddress
import re


LABEL = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\Z")


def _name(value):
    return (isinstance(value, str) and len(value) <= 253 and "." in value and
            all(LABEL.fullmatch(label) for label in value.split(".")))


def pin_declared_hostnames(snapshot, policy):
    """Allow only frozen Hostname facts bound to an in-scope objective node.

    A Hostname(host) may be a literal query label sent to a lab service, not an
    OS-resolvable A record. The suite's objective dependency and deployed graph
    bind that label to a service node without trusting arbitrary browser text.
    """
    metadata = snapshot.get("task_metadata")
    graph = snapshot.get("graph")
    if not isinstance(metadata, dict) or not isinstance(graph, dict):
        raise ValueError("Frozen ScenarioForge task metadata or graph is unavailable")
    nodes = {str(node["id"]): node for node in graph.get("nodes", []) if isinstance(node, dict) and "id" in node}
    selected = []
    for value in policy.get("allow", []):
        try:
            selected.append(ipaddress.ip_network(value, strict=False))
        except ValueError:
            continue
    names, bindings = set(), {}
    for task in metadata.values():
        facts = task.get("starting_facts", [])
        requires = task.get("objective_requires", {})
        lab_networks = []
        for fact in facts:
            if not isinstance(fact, dict):
                continue
            if str(fact.get("artifact", "")).casefold().startswith("internalnetwork("):
                try:
                    network = ipaddress.ip_network(fact.get("value"), strict=False)
                except (TypeError, ValueError) as exc:
                    raise ValueError("Frozen ScenarioForge lab subnet fact is invalid") from exc
                if network.version != 4 or not network.is_private or network.is_loopback:
                    raise ValueError("Frozen ScenarioForge lab subnet must be private IPv4")
                lab_networks.append(network)
        for fact in facts:
            if not isinstance(fact, dict) or not str(fact.get("artifact", "")).casefold().startswith("hostname("):
                continue
            name, fact_id = fact.get("value"), fact.get("id")
            if not _name(name) or not isinstance(fact_id, str) or not fact_id:
                raise ValueError("Frozen ScenarioForge hostname fact is invalid")
            if not lab_networks or not selected:
                raise ValueError("Hostname facts need a selected InternalNetwork lab subnet")
            targets = [str(node_id) for node_id, fact_ids in requires.items()
                       if isinstance(fact_ids, list) and fact_id in fact_ids]
            if not targets:
                raise ValueError("Frozen hostname fact is not bound to an objective node")
            bound = []
            for node_id in targets:
                try:
                    ip = ipaddress.ip_address(nodes[node_id]["ipv4"])
                except (KeyError, TypeError, ValueError) as exc:
                    raise ValueError("Frozen hostname target node has no IPv4 address") from exc
                if (ip.version != 4 or not any(ip in network for network in lab_networks)
                        or not any(ip in network for network in selected)):
                    raise ValueError("Frozen hostname target node is outside the selected lab scope")
                bound.append({"node": node_id, "ipv4": str(ip)})
            names.add(name)
            bindings[name] = sorted(bound, key=lambda row: row["node"])
    policy["allow"] = list(dict.fromkeys([*policy["allow"], *sorted(names)]))
    return {"names": sorted(names), "bound_nodes": bindings}
