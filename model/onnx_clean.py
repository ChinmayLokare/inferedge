"""Make an exported ONNX graph file byte-identical on every machine.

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
