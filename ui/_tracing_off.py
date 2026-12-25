"""Switch LangChain / LangSmith tracing off for every run of the app.

Imported first thing by ui/webui.py, before gradio or any langchain module is
imported. The app never wants run data sent to a tracing service, whatever the
user's environment says, so every switch the libraries read is set to "false"
here.

There are five, listed in the order in which the libraries read them. For the
question "is tracing on" the first one that is not blank wins
(LANGSMITH_TRACING_V2, then LANGCHAIN_TRACING_V2, then LANGSMITH_TRACING, then
LANGCHAIN_TRACING), so all of them must say false. The last two
(LANGCHAIN_TRACING and LANGCHAIN_HANDLER) also make every AI call stop with an
error when they hold anything but an "off" value, so they are set too.
"""
from __future__ import annotations

import os

SWITCHES = (
    "LANGSMITH_TRACING_V2",
    "LANGCHAIN_TRACING_V2",
    "LANGSMITH_TRACING",
    "LANGCHAIN_TRACING",
    "LANGCHAIN_HANDLER",
)


def force_tracing_off() -> None:
    for name in SWITCHES:
        os.environ[name] = "false"


force_tracing_off()
