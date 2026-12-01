# Contributing to addhOn

## Language policy

This project separates **code** from **interface**:

- **Code is English-only.** All source code, comments, docstrings, log messages,
  and internal/log-only error strings must be in English and ASCII. The end user
  never reads the code, so it stays in one language. This is enforced by
  `tests/test_code_is_english.py`, which fails on any non-ASCII character in
  `custom_components/addhon/**/*.py` (a tiny allow-list covers scientific unit
  symbols like `µg/m³` that are device data, not language).

- **The interface is multi-language.** Every user-facing string goes through
  Home Assistant's translation system in `custom_components/addhon/translations/`
  (currently `en`, `it`, `fr`, `pt`, `pt-BR`, `de`, `es`, `pl` and `nl`), never
  hardcoded in the code:
  - **Entity names**: set `_attr_translation_key` (entities use
    `_attr_has_entity_name`) and add `entity.<platform>.<key>.name` to the
    translations. Do not set a hardcoded `name=` / `_attr_name`.
  - **Services**: keep the field schema/selectors in `services.yaml`; put the
    service and field `name`/`description` in the `services` block of the
    translations.
  - **User-facing errors**: raise
    `HomeAssistantError(translation_domain=DOMAIN, translation_key=..., translation_placeholders=...)`
    and add the message to the `exceptions` block. The `{placeholders}` in the
    message must match the keys passed in code.
  - **Sensor states**: sensors with a fixed value set use
    `SensorDeviceClass.ENUM`. The value function returns a stable English machine
    key (or `None` for unknown), and the labels live under
    `entity.sensor.<key>.state.<machine_key>`. Keep the description `options` in
    sync with the `state` keys in both languages (enforced by
    `tests/test_entity_translation_keys.py`). Free-text values (program names,
    raw error codes) are device data and stay unmapped.

Every language listed in `LANGS` of `tests/test_translations.py` must keep the key
structure of `en.json` (enforced by `tests/test_translations.py` and
`tests/test_entity_translation_keys.py`). Add a key to all of them at once. Use plain
text: no emoji, no long dashes.

## Running the tests

```bash
python3 -B -m pytest tests/ -q
```

CI also runs `hassfest` and HACS validation.

Never edit `custom_components/addhon/manifest.json`, the `version` field
included. The release tag is the source of truth: `release-intake` writes the
version onto `dev` and commits it itself, and `release-guard` and
`post-merge-release` refuse a release whose manifest and tag disagree. A bump by
hand only breaks that check. See [docs/release-workflow.md](docs/release-workflow.md).
