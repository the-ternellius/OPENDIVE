# OpenPeeP

Open-source voice computer use for macOS: talk to your Mac and Peep does it, live.

This package is the OpenPeeP harness. It holds:
- the planner, which streams JSON Lines that start running as each line arrives;
- the macOS fast paths: accessibility, menus, keys, apps;
- the safety review: a countdown before sends, confirmation for deletes and payments;
- the drawings, dictation and background waits;
- the UI server the OpenPeeP app talks to.

```sh
pip install opendive
opendive doctor     # what is missing, in plain words
opendive serve      # the harness for the OpenPeeP app
```

The Dexter-1 pointer model, the "hands" for screens without accessibility, is optional and not on PyPI. Install its client from GitHub, then run its server on this Mac with `opendive dexter-server`. `opendive doctor` prints the exact command.

The menu-bar app, the fast speech recognizer and setup scripts live in the repository: https://github.com/the-ternellius/OpenPeeP

Apache-2.0.
