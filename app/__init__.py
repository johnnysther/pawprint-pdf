VERSION = "5.0"



def _one_at_a_time():
    """Lets only one thread at a time read a component that has not been read yet, and returns the lock taken for that. If two threads start reading components that
    call each other internally, like numpy, from different places, they wait on each other,
    and instead of hanging, Python hands out a half-read component. This lock is always taken before each component's own lock, so they never tangle. Calls into
    already-read components skip it, so nothing slows down.
    Never wait on another lock while holding this one, so the top level of a component must not wait for threads or take widgets.FZ."""
    import _frozen_importlib as real
    import threading
    if gate := getattr(real._find_and_load, "gate", None):
        return gate
    gate, load = threading.RLock(), real._find_and_load

    def _find_and_load(name, import_):
        with gate:
            return load(name, import_)
    _find_and_load.gate, _find_and_load.load = gate, load
    real._find_and_load = _find_and_load
    return gate


GATE = _one_at_a_time()

LARGE = 150_000_000  # Images with more than twice this many pixels are not opened. With Pillow's default, a phone's 200-megapixel photo would not open


class _Again:
    """If reading a component fails, roll back to the state before the read so the next use reads it from the start. Otherwise a half-read component stays behind and
    one error disables that feature until the program is closed."""

    def __init__(self, loader):
        self.loader = loader

    def __getattr__(self, name):
        return getattr(self.loader, name)

    def create_module(self, spec):
        return self.loader.create_module(spec)

    def exec_module(self, m):
        spec, d = m.__spec__, m.__dict__
        was = dict(d)
        try:
            self.loader.exec_module(m)
        except BaseException as e:
            for k in [k for k in d if k not in was]:
                del d[k]
            d.update(was)
            spec.loader_state["is_loading"] = False
            if isinstance(e, (OSError, EOFError, SystemExit)):
                raise ImportError(f"{spec.name}: {e}", name=spec.name) from e
            raise
        if spec.name == "PIL.Image":
            d["MAX_IMAGE_PIXELS"] = LARGE
        spec.loader = m.__loader__ = self.loader


def _later(*names):
    """A component for which only the name is made, read on first use. It is not needed to view a document, so reading it at startup would delay the first page.
    Callers use it the same way, as in `from . import ops`. Writing `from .ops import name` reads it right then."""
    import sys
    from importlib.util import LazyLoader, find_spec, module_from_spec
    for at in names:
        if at not in sys.modules:
            spec = find_spec(at)
            spec.loader = LazyLoader(_Again(spec.loader))
            sys.modules[at] = m = module_from_spec(spec)
            spec.loader.exec_module(m)
            spec.loader_state["lock"] = GATE
            home, _, name = at.rpartition(".")
            setattr(sys.modules[home], name, m)
        elif at == "PIL.Image":
            sys.modules[at].MAX_IMAGE_PIXELS = LARGE


_later("PIL.Image", "PIL.ImageChops", "PIL.ImageFilter", "PIL.ImageOps", *(f"{__name__}.{n}" for n in ("blanks", "convert", "forms", "ocr", "openwith", "ops", "samples", "sheets", "suggest", "textedit")))
