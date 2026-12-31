"""Make an exported ONNX graph file byte-identical on every machine.

Two differences were found between a Windows and a Linux export of the same
model (CI annotations, M2 Problem 8): per-node debug metadata, and the order
of node attributes. Both are removed or normalized here.

torch.onnx.export records debug metadata on every node (for example
`pkg.torch.onnx.stack_trace`, which holds Python source paths). Those paths
differ between Windows and Linux, so the same export gave a different graph
checksum in CI than on the development machine, and the worker refused the
file (M2 step 11). The entries are for debugging only: dropping them changes
neither the graph nor the weights (external data is left untouched).
"""

from pathlib import Path

import onnx


def strip_node_metadata(model: onnx.ModelProto) -> int:
    """Remove every node's metadata_props, in subgraphs too. Returns how many."""
    removed = 0

    def visit(graph: onnx.GraphProto) -> None:
        nonlocal removed
        for node in graph.node:
            removed += len(node.metadata_props)
            del node.metadata_props[:]
            # Attribute order has no meaning in ONNX, but the exporter wrote
            # Gemm, LayerNormalization and Shape attributes in a different
            # order on Linux than on Windows. Sort them by name.
            ordered = sorted(node.attribute, key=lambda a: a.name)
            del node.attribute[:]
            node.attribute.extend(ordered)
            for attr in node.attribute:
                if attr.type == onnx.AttributeProto.GRAPH:
                    visit(attr.g)
                for sub in attr.graphs:
                    visit(sub)

    visit(model.graph)
    return removed


def clean_file(path: Path) -> int:
    """Rewrite the graph file at `path` without node metadata. The weights in
    the external data file are neither loaded nor rewritten."""
    model = onnx.load(str(path), load_external_data=False)
    removed = strip_node_metadata(model)
    onnx.save(model, str(path))
    return removed


def fingerprint(path: Path) -> dict[str, str]:
    """A short hash of each part of the graph file, to find which part
    differs between two machines (printed by CI as annotations)."""
    import hashlib

    model = onnx.load(str(path), load_external_data=False)

    def h(data: bytes) -> str:
        return hashlib.sha256(data).hexdigest()[:10]

    g = model.graph
    parts = {
        "producer": f"{model.producer_name} {model.producer_version} ir{model.ir_version}",
        "opsets": h(b"".join(o.SerializeToString() for o in model.opset_import)),
        "model_metadata": h(b"".join(p.SerializeToString() for p in model.metadata_props)),
        "graph_metadata": h(b"".join(p.SerializeToString() for p in g.metadata_props)),
        "nodes": h(b"".join(n.SerializeToString() for n in g.node)),
        "node_names": h("\n".join(n.name for n in g.node).encode()),
        "initializers": h(b"".join(t.SerializeToString() for t in g.initializer)),
        "inputs_outputs": h(b"".join(v.SerializeToString() for v in [*g.input, *g.output])),
        "value_info": h(b"".join(v.SerializeToString() for v in g.value_info)),
        "functions": h(b"".join(f.SerializeToString() for f in model.functions)),
        "doc": h((model.doc_string + g.doc_string).encode()),
    }
    for p in g.metadata_props:
        parts[f"graph_metadata[{p.key}]"] = h(p.value.encode())
    by_op: dict[str, list[bytes]] = {}
    for n in g.node:
        by_op.setdefault(n.op_type, []).append(n.SerializeToString())
    for op, blobs in sorted(by_op.items()):
        parts[f"op[{op}]x{len(blobs)}"] = h(b"".join(blobs))[:6]
    return parts


if __name__ == "__main__":
    import sys

    for arg in sys.argv[1:]:
        for key, value in fingerprint(Path(arg)).items():
            print(f"{Path(arg).name} {key} {value}")
