"""Reference reducer for `graph.patch` events (what a consumer such as the dashboard or the hub's `GET /state` should do).

Apply order inside one patch: `remove_nodes` (each removal also drops the node's
incident edges), then `add_nodes`, then `update_nodes` (full node replacement),
then `add_edges` (upsert by source/target/kind; skipped if an endpoint is missing).
Applying the same patch twice gives the same graph.
"""
from __future__ import annotations

import copy


def empty() -> dict:
    return {"nodes": {}, "edges": {}}


def apply_patch(graph: dict, patch: dict) -> dict:
    nodes, edges = graph["nodes"], graph["edges"]
    for nid in patch.get("remove_nodes", []):
        nodes.pop(nid, None)
        for key in [k for k in edges if nid in (k[0], k[1])]:
            del edges[key]
    for node in patch.get("add_nodes", []) + patch.get("update_nodes", []):
        nodes[node["id"]] = copy.deepcopy(node)
    for e in patch.get("add_edges", []):
        if e["source"] in nodes and e["target"] in nodes:
            edges[(e["source"], e["target"], e["kind"])] = copy.deepcopy(e)
    return graph


def as_sorted(graph: dict) -> dict:
    return {
        "nodes": sorted(graph["nodes"].values(), key=lambda n: n["id"]),
        "edges": sorted(graph["edges"].values(), key=lambda e: (e["source"], e["target"], e["kind"])),
    }
