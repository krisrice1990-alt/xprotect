"""Load pure integration modules by file path (no HA needed)."""
import importlib.util, pathlib, sys
_COMPONENT = pathlib.Path(__file__).resolve().parent.parent / "custom_components" / "xprotect"
def load(name):
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, _COMPONENT / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module
