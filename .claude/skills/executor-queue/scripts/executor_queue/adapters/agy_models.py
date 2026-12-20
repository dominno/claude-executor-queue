"""agy model preflight (ADAPTERS): refuse a configured agy model that `agy models` does not list.

agy-bridge has no model listing of its own (its doctor only counts the lines of `agy models`), so xq runs the agy CLI
itself, in an empty temporary folder, with no prompt and no files. When that cannot run, the optional allow-list
agy.models in .agents/config.json is used instead; with neither, a configured model is refused (unknown is never
green). No configured model means agy's own default: nothing to check and nothing is run.
"""

import re
import shutil
import tempfile

from ..core.config import AGY_MODEL_RE, config
from ..core.util import display_name
from ..port import runner

AGY_MODELS_TIMEOUT = 30
AGY_MODELS_SHOWN = 12


def listed_agy_models(output):
    """Model names from `agy models` output: the first field of each "<name><TAB><label>" line; a line that is a
    single name also counts. Progress lines such as "Fetching available models..." are skipped."""
    names = []
    for line in output.splitlines():
        if '\t' in line:
            name = line.split('\t', 1)[0].strip()
        else:
            words = line.split()
            name = words[0] if len(words) == 1 else ''
        if AGY_MODEL_RE.fullmatch(name) and re.search(r'[-_.]', name) and name not in names:
            names.append(name)
    return names


def agy_models_listing():
    """(model names, None) from `agy models`, or (None, reason) when agy cannot list them."""
    exe = shutil.which('agy')
    if not exe:
        return None, 'agy is not on PATH'
    with tempfile.TemporaryDirectory(prefix='xq-agy-models-') as folder:
        result = runner.run([exe, 'models'], cwd=folder, timeout=AGY_MODELS_TIMEOUT, stdin_null=True)
    if result.returncode:
        tail = runner.redact_secrets((result.stderr or result.stdout or '').strip())[-200:]
        return None, 'agy models exited {}{}'.format(result.returncode, ': ' + tail if tail else '')
    names = listed_agy_models(result.stdout or '')
    return (names, None) if names else (None, 'agy models listed no model')


def agy_configured_model(root, model=None):
    """The model an agy job will use: an explicit one, else agy.model from .agents/config.json, else None."""
    return model or config(root).get('agy', {}).get('model')


def agy_model_refusals(root, model=None):
    """Preflight refusals for the agy model (empty: OK); prints what was checked against which list."""
    model = agy_configured_model(root, model)
    if not model:
        print('agy model: agy default (no model configured; not checked)')
        return []
    if not AGY_MODEL_RE.fullmatch(model):
        return ['agy model "{}" is not a valid model name'.format(display_name(model)[:80])]
    names, reason = agy_models_listing()
    source = 'agy models'
    if names is None:
        allowed = config(root).get('agy', {}).get('models')
        if not allowed:
            return ['cannot check agy model {}: {}; fix agy (agy-bridge doctor), or set the allow-list agy.models in '
                    '.agents/config.json'.format(model, reason)]
        print('NOTE {}; checking agy model {} against agy.models in .agents/config.json'.format(reason, model))
        names, source = allowed, 'agy.models in .agents/config.json'
    if model not in names:
        shown = ', '.join(names[:AGY_MODELS_SHOWN]) + (', ...' if len(names) > AGY_MODELS_SHOWN else '')
        return ['agy model {} is not listed by {} (listed: {}); pick a listed model with --model or agy.model in '
                '.agents/config.json'.format(model, source, shown)]
    print('agy model {}: listed by {}'.format(model, source))
    return []
