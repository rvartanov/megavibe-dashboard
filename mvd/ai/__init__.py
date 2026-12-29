"""AI: the layer through which every function asks a model (ADR 0029), and voice at the Concierge
(ADR 0022): speech to text and back."""

from __future__ import annotations

from mvd.ai import web
from mvd.ai.layer import SETTINGS as LAYER_SETTINGS
from mvd.ai.layer import Layer
from mvd.ai.voice import ACTION as VOICE
from mvd.ai.voice import SCHEMA, SETTINGS, Voice
from mvd.core.actions import Action, Risk
from mvd.core.context import Core
from mvd.core.domain import Domain
from mvd.core.packages import Part
from mvd.core.settings import TopicStatus

ACTIONS = (Action("ai.overview.read", Risk.READ, "action.ai.overview.read"), VOICE)


def setup(core: Core) -> list[TopicStatus]:
    return [Voice(core).status()]


def microphone(core: Core) -> bool:
    return Voice(core).source() is not None


PACKAGES = (
    Part(
        "concierge",
        look=("ai.overview.read",),
        work=("ai.voice.use",),
    ),
)


DOMAIN = Domain(
    name="ai",
    label="domain.ai",
    icon="bot",
    actions=ACTIONS,
    packages=PACKAGES,
    schemas=(SCHEMA,),
    router=web.router,
    settings=(*SETTINGS, *LAYER_SETTINGS),
    setup=setup,
    microphone=microphone,
    ai_port=lambda core: Layer(core.settings),
    # No menu entry until the domain is built (ADR 0011).
    order=70,
)
