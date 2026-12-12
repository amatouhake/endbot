# endbot-core

Shared, Endstone-free logic for Endbot: principals, the operation registry, the command grammar, authorization and
controller policy, Groups, the script store, scripting and its runner processes, the ordered command worker, the
menu views and i18n.

Both the Endstone plugin and `endbotd` import this package, so it must not import `endstone`. Tests live with the
plugin suite today because they exercise the same behaviour through the command surface:

```bash
PYTHONPATH=plugin/endbot/src:core/src python3 -m unittest discover -s plugin/endbot/tests -v
```

The operator bundle includes the `endbot-core[web]` extra. For an endbotd installation from source that serves the
web, use Python 3.11 or later and install `python -m pip install "./core[web]"` from the repository root. Neither
the CLI nor a plugin-only installation needs the extra.
