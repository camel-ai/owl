"""Unit tests for GAIABenchmark._prepare_task spreadsheet suffix handling."""

import importlib.util
import pathlib
import sys
import types


def _load_gaia_module():
    gaia_path = pathlib.Path(__file__).resolve().parents[1] / "owl" / "utils" / "gaia.py"
    stubs = {}
    for name in (
        "camel",
        "camel.benchmarks",
        "camel.logger",
        "camel.models",
        "camel.societies",
        "camel.tasks",
        "camel.toolkits",
        "camel.types",
        "owl",
        "owl.utils",
        "owl.utils.common",
        "owl.utils.enhanced_role_playing",
        "tqdm",
    ):
        if name not in sys.modules:
            m = types.ModuleType(name)
            stubs[name] = m
            sys.modules[name] = m
    if "owl.utils.common" in stubs:
        stubs["owl.utils.common"].extract_pattern = lambda *a, **k: None
    if "camel.benchmarks" in stubs:
        stubs["camel.benchmarks"].BaseBenchmark = object
    if "camel.logger" in stubs:
        stubs["camel.logger"].get_logger = lambda *a, **k: types.SimpleNamespace(info=lambda *a, **k: None, warning=lambda *a, **k: None, error=lambda *a, **k: None)
    if "camel.models" in stubs:
        stubs["camel.models"].BaseModelBackend = object
        stubs["camel.models"].ModelFactory = object
    if "camel.societies" in stubs:
        stubs["camel.societies"].RolePlaying = object
    if "camel.tasks" in stubs:
        stubs["camel.tasks"].Task = object
    if "camel.toolkits" in stubs:
        stubs["camel.toolkits"].FunctionTool = object
    if "camel.types" in stubs:
        stubs["camel.types"].ModelPlatformType = object
        stubs["camel.types"].ModelType = object
    if "owl.utils.enhanced_role_playing" in stubs:
        stubs["owl.utils.enhanced_role_playing"].run_society = lambda *a, **k: None
        stubs["owl.utils.enhanced_role_playing"].OwlGAIARolePlaying = object
    if "tqdm" in stubs:
        stubs["tqdm"].tqdm = lambda x, **k: x

    try:
        spec = importlib.util.spec_from_file_location("owl.utils.gaia", gaia_path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    finally:
        for name in stubs:
            sys.modules.pop(name, None)


def test_prepare_task_recognizes_xls_suffix(tmp_path):
    mod = _load_gaia_module()
    bench = mod.GAIABenchmark.__new__(mod.GAIABenchmark)
    for ext in (".xls", ".xlsx", ".csv"):
        f = tmp_path / f"sample{ext}"
        f.write_text("a,b\n1,2\n")
        task = {"file_name": str(f), "Question": "Compute the sum."}
        ok, err = bench._prepare_task(task)
        assert ok is True
        assert err is None
        assert "excel toolkit" in task["Question"]
