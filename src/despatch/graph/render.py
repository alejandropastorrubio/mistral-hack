"""Consumer examples for Block 4 (no UI is rendered here).

`cytoscape_elements(snapshot)` maps the live snapshot to Cytoscape element objects.
`parent` is copied as `semantic_parent`, NOT as Cytoscape's compound `parent`, because
compound nesting draws enclosing boxes instead of the left-to-right hierarchy. Use
`depth` (0 topic, 1 subtopic, 2 MP card) for the horizontal columns.
"""
from __future__ import annotations

import copy


def cytoscape_elements(snapshot: dict) -> list[dict]:
    out = []
    for n in snapshot["nodes"]:
        data = copy.deepcopy(n)
        data["semantic_parent"] = data.pop("parent", None)
        classes = [n["kind"]]
        if n["kind"] == "mp":
            classes.append(f"summary-{n['summary_status']}")
        if n["kind"] == "subtopic":
            classes.append(f"grouping-{n['grouping']}")
        out.append({"group": "nodes", "data": data, "classes": " ".join(classes)})
    for e in snapshot["edges"]:
        out.append({"group": "edges", "classes": "membership",
                    "data": {"id": f"{e['source']}|{e['kind']}|{e['target']}", **e}})
    return out
