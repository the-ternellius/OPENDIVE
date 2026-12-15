# opendive-asr

The fast on-device speech recognizer for OPENDIVE: a small program around [tinyasr](https://github.com/dkaraush/tinyasr), the streaming recognizer behind Telegram's on-device dictation.

- **Speed.** On a base M3 it uses about 15% of one second of CPU per second of audio. It decides that you finished a sentence 0.23–0.29 s after your last word, and a whole phrase is recognized in 64–109 ms.
- **Mixed languages.** One pack covers several languages, so "Сделай full screen на YouTube" comes out right. There are packs for more than 70 languages.
- **Small.** About 32 MB per pack.

Build it and download the pack that matches your macOS languages:

```bash
scripts/setup-asr.sh
```

This puts the helper and the models in `~/.opendive/asr`. The app uses it automatically and falls back to Apple's recognizer when it is missing. To force one or the other, set `voiceEngine` to `tinyasr` or `apple`:

```bash
defaults write dev.opendive.app voiceEngine apple
```

## How it talks to the app

The app writes the microphone into the helper's stdin as mono float32 at 16 kHz. The helper prints tinyasr's events to stdout, one JSON array per line: `partial` (words that may still change), `commit` (final words), `eou` (end of turn at a pause, with a probability) and `language`.

## License

tinyasr and its models are GPL-3.0-or-later, so this helper (`opendive_asr.c`) is GPL-3.0-or-later too. It is a separate program that the OPENDIVE app only talks to through pipes; the rest of OPENDIVE stays under the Apache License 2.0. Neither tinyasr nor its models are stored in this repository: `setup-asr.sh` downloads them from their own repository.
