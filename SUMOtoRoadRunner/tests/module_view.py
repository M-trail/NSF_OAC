"""
File: tests/module_view.py

Several modules read, and stubbed, as one namespace.

A test stubs a boundary by replacing a name: F.nominatim_search = stub. Each
module looks names up in its own namespace, so a stub set only where a function
is defined never reaches the modules that imported it. Setting a name on a view
sets it in every module of the group that has it.
"""

import importlib

# Each group and the modules it reads as one.
GROUPS = {
    "flow": (
        "sumotoroadrunner.flow.output",
        "sumotoroadrunner.flow.common",
        "sumotoroadrunner.flow.messages",
        "sumotoroadrunner.flow.build",
        "sumotoroadrunner.flow.places",
        "sumotoroadrunner.flow.center_point",
        "sumotoroadrunner.flow.new_request",
        "sumotoroadrunner.flow.turns",
    ),
    "generation": (
        "sumotoroadrunner.generation.progress",
        "sumotoroadrunner.shared.paths",
        "sumotoroadrunner.generation.geocoding",
        "sumotoroadrunner.generation.area",
        "sumotoroadrunner.generation.road_filter",
        "sumotoroadrunner.generation.netconvert",
        "sumotoroadrunner.generation.build",
    ),
}


class ModuleView:
    """Several modules read as one namespace."""

    def __init__(self, name: str):
        modules = [importlib.import_module(m) for m in GROUPS[name]]
        object.__setattr__(self, "_name", name)
        object.__setattr__(self, "_modules", modules)

    def __getattr__(self, attr):
        found = [getattr(m, attr) for m in self._modules if hasattr(m, attr)]
        if not found:
            raise AttributeError(f"{self._name} has no {attr!r}")
        first = found[0]
        # Every module holds the same object unless a test replaced it in one
        # of them directly, which would make the group ambiguous.
        if any(other is not first for other in found[1:]):
            raise AttributeError(f"{self._name}.{attr} differs between its modules")
        return first

    def __setattr__(self, attr, value):
        hit = False
        for module in self._modules:
            if hasattr(module, attr):
                setattr(module, attr, value)
                hit = True
        if not hit:
            raise AttributeError(f"{self._name} has no {attr!r} to replace")


def module_group(name: str) -> ModuleView:
    """The modules of group `name` ("flow" or "generation"), read and stubbed as one."""
    return ModuleView(name)
