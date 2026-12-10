"""Validated YAML edits shared by the visual editor and file persistence."""

import yaml

from tm_builder.definition import MachineDefinition, parse_definition


# libyaml, when PyYAML includes it, for output that is not written to disk.
_Loader = getattr(yaml, 'CSafeLoader', yaml.SafeLoader)
_CheckDumper = getattr(yaml, 'CSafeDumper', yaml.SafeDumper)


class _Action(list):
    """Keep read/write/move triples compact in the regenerated YAML."""


class _Names(list):
    """Keep a group's state list on one line."""


class _Dumper(yaml.SafeDumper):
    pass


def _flow_list(dumper, value):
    return dumper.represent_sequence('tag:yaml.org,2002:seq', value, flow_style=True)


_Dumper.add_representer(_Action, _flow_list)
_Dumper.add_representer(_Names, _flow_list)


def _dump(value):
    def prepare(item, key=None):
        if key == 'groups' and isinstance(item, dict):
            return {name: _Names(members) for name, members in item.items()}
        if isinstance(item, dict):
            return {child_key: [_Action(action) for action in child]
                    if child_key == 'tapes' and isinstance(child, list)
                    else prepare(child, child_key) for child_key, child in item.items()}
        if isinstance(item, list):
            return [prepare(child) for child in item]
        return item
    return yaml.dump(prepare(value), Dumper=_Dumper, sort_keys=False, allow_unicode=True)


def edit_yaml(source: str, changes: dict) -> str:
    """Replace changed top-level fields, retaining untouched YAML and grouped rules.

    Comments inside a replaced field are regenerated along with that field.
    """
    if not isinstance(changes, dict) or not changes:
        raise ValueError('Expected nonempty machine changes.')
    allowed = set(MachineDefinition.model_fields)
    if set(changes) - allowed:
        raise ValueError('Unknown machine fields.')
    definition, _ = parse_definition(source)
    before = definition.model_dump(by_alias=True, mode='json', exclude_none=True)
    candidate = {**before, **changes}
    # Validate semantics before touching the file, including deterministic rules.
    parse_definition(yaml.dump(candidate, Dumper=_CheckDumper, sort_keys=False, allow_unicode=True))
    original = yaml.load(source, Loader=_Loader)
    changed = {key: value for key, value in changes.items() if before.get(key) != value}
    if 'transitions' in changed and isinstance(original['transitions'], dict):
        groups = {state: [] for state in original['transitions'] if state in candidate['states']}
        for rule in changed['transitions']:
            groups.setdefault(rule['from'], []).append({k: v for k, v in rule.items() if k != 'from'})
        changed['transitions'] = groups
    # libyaml counts positions from after a byte order mark; Python counts it.
    root = yaml.compose(source, Loader=yaml.SafeLoader if source.startswith('\ufeff') else _Loader)
    if root.flow_style:
        return _dump({**original, **changed})
    replacements = []
    for key, value in root.value:
        if key.value not in changed:
            continue
        text = _dump({key.value: changed.pop(key.value)})
        end = value.end_mark.index
        # Scalar values end before their newline; collections normally include it.
        if end < len(source) and source[end] in '\r\n':
            text = text.rstrip('\n')
        replacements.append((key.start_mark.index, end, text))
    for start, end, text in reversed(replacements):
        source = source[:start] + text + source[end:]
    if changed:
        source = source.rstrip() + '\n' + _dump(changed)
    # Aliases and unusual YAML layouts must never result in invalid persisted YAML.
    parse_definition(source)
    return source
