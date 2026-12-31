"""A tab that talks and listens, with no outside service. A test fixture.

``views/talk.html`` starts a tone by itself, opens a live connection to itself, shows the agent's
answer as it is written, covers the conversation, has CLIO listen, and hears the microphone. What a
real one adds is a service that turns the words into a face and a voice. gact-tui's
``journey-voice-tab.spec.ts`` drives it.
"""

from clio import Capability, Plugin, Tab


class TalkingTab(Plugin):
    """Shows the agent's answers as they are written, and takes what you say as your message."""

    id = "talking-tab"
    title = "Talking tab"
    version = "1.0.0"
    tabs = [Tab("talk", title="Voice", icon="audio-lines", page="views/talk.html")]
    capabilities = [
        Capability.live_connections,
        Capability.microphone,
        Capability.answer,
        Capability.thinking,
        Capability.send_messages,
    ]
