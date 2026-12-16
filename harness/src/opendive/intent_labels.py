"""The few safe first steps a half-said request can start at once, as a multilingual embedding model is asked to
match them (shared by the harness and the embedding process; no imports, so both can load it)."""

PREFIX = "Instruct: Which computer action does this spoken command start with?\nQuery: "

SPOTLIGHT = "open Spotlight search"
APP = "open an app"
TAB = "open a new browser tab"
CHAT = "talking to people, not a command"
LABELS = (SPOTLIGHT, APP, TAB, CHAT, "scroll the page", "close the window", "type or write some text")
