"""'send the' is a misheard 'send that': a whole chunk of it is the send command."""

import importlib.machinery
import importlib.util
import sys
from pathlib import Path

_PATH = Path(__file__).resolve().parents[1] / "bin" / "omp-voice-controller"
_loader = importlib.machinery.SourceFileLoader("omp_voice_controller_send_alias", str(_PATH))
_spec = importlib.util.spec_from_loader(_loader.name, _loader)
assert _spec and _spec.loader
controller = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = controller
_spec.loader.exec_module(controller)


def test_send_the_alone_is_the_send_command():
    for heard in ("send the", "Send the.", "send, the!"):
        matched = controller.idle_command(heard)
        assert matched is not None, heard
        assert matched["action"] == "sent", heard
        assert matched["phrase"] == "send that", heard


def test_send_it_alone_is_still_the_send_command():
    matched = controller.idle_command("send it")
    assert matched is not None and matched["action"] == "sent"


def test_send_the_inside_a_longer_chunk_does_not_send():
    for heard in ("send the report", "please send the", "I will send the", "send the draft to the team"):
        matched = controller.match_command(heard)
        assert matched is None or matched["action"] != "sent", heard
