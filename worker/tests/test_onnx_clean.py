"""model/onnx_clean.py: node debug metadata goes, the graph stays (synthetic graph)."""

import sys
from pathlib import Path

import onnx
from onnx import TensorProto, helper

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "model"))
from onnx_clean import clean_file, strip_node_metadata  # noqa: E402


def tiny_model(stack_trace: str) -> onnx.ModelProto:
    node = helper.make_node("Relu", ["x"], ["y"], name="relu")
    node.metadata_props.add(key="pkg.torch.onnx.stack_trace", value=stack_trace)
    graph = helper.make_graph(
        [node],
        "g",
        [helper.make_tensor_value_info("x", TensorProto.FLOAT, [1])],
        [helper.make_tensor_value_info("y", TensorProto.FLOAT, [1])],
    )
    return helper.make_model(graph, producer_name="test")


def test_strip_removes_node_metadata_and_keeps_nodes():
    model = tiny_model(r"C:\Users\someone\site-packages\torch\nn\functional.py:1")
    assert strip_node_metadata(model) == 1
    assert len(model.graph.node) == 1
    assert model.graph.node[0].op_type == "Relu"
    assert len(model.graph.node[0].metadata_props) == 0


def test_cleaned_files_match_across_machines(tmp_path):
    windows, linux = tmp_path / "w.onnx", tmp_path / "l.onnx"
    onnx.save(tiny_model(r"C:\Users\a\torch\functional.py:1"), str(windows))
    onnx.save(tiny_model("/home/runner/torch/functional.py:1"), str(linux))
    assert windows.read_bytes() != linux.read_bytes()

    clean_file(windows)
    clean_file(linux)
    assert windows.read_bytes() == linux.read_bytes()


def test_attribute_order_is_normalized(tmp_path):
    def with_order(names):
        node = helper.make_node("Gemm", ["a", "b"], ["y"], name="gemm")
        values = {"transA": 0, "transB": 1, "alpha": 1.0, "beta": 1.0}
        for name in names:
            node.attribute.append(helper.make_attribute(name, values[name]))
        graph = helper.make_graph(
            [node],
            "g",
            [
                helper.make_tensor_value_info("a", TensorProto.FLOAT, [1, 1]),
                helper.make_tensor_value_info("b", TensorProto.FLOAT, [1, 1]),
            ],
            [helper.make_tensor_value_info("y", TensorProto.FLOAT, [1, 1])],
        )
        return helper.make_model(graph, producer_name="test")

    one, two = tmp_path / "1.onnx", tmp_path / "2.onnx"
    onnx.save(with_order(["transA", "transB", "alpha", "beta"]), str(one))
    onnx.save(with_order(["alpha", "beta", "transA", "transB"]), str(two))
    assert one.read_bytes() != two.read_bytes()
    clean_file(one)
    clean_file(two)
    assert one.read_bytes() == two.read_bytes()
