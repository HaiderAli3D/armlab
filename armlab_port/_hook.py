"""Adds ArmLab's virtual arm to pyserial. armlab_port.pth imports this at every start of Python, so it
does next to nothing until a program imports pyserial, and must never break or print anything.

Set the environment variable ARMLAB_PORT=0 to switch it off."""
import os
import sys

MODULES = ("serial", "serial.tools.list_ports")


def _patch(module):
    try:
        from . import _serial
        _serial.patch(module)
    except Exception:
        pass                    # an unknown pyserial, or another package called "serial"


class _Finder:
    """Finds these two modules like everyone else does, and has them patched once they are loaded."""

    @classmethod
    def find_spec(cls, name, path=None, target=None):
        if name not in MODULES:
            return None
        for finder in sys.meta_path:
            find = None if finder is cls else getattr(finder, "find_spec", None)
            spec = find(name, path, target) if find else None
            if spec is not None:
                cls._wrap(spec.loader)
                return spec
        return None

    @staticmethod
    def _wrap(loader):
        try:
            load = loader.exec_module

            def exec_module(module):
                load(module)
                _patch(module)
            loader.exec_module = exec_module
        except AttributeError:
            pass


def install():
    if os.environ.get("ARMLAB_PORT") == "0" or _Finder in sys.meta_path:
        return
    sys.meta_path.insert(0, _Finder)
    for name in MODULES:
        if name in sys.modules:
            _patch(sys.modules[name])


install()
