"""Checks for silent definition corruption and multi-tape execution semantics."""

from pathlib import Path
import unittest

import yaml

from tm_builder.definition import DefinitionError, parse_definition
from tm_builder.diagram import machine_diagram
from tm_builder.simulation import simulate

SOURCE = (Path(__file__).resolve().parent / 'fixtures/machines/copy.yaml').read_text()
SINGLE = (Path(__file__).resolve().parent / 'fixtures/machines/single_tape.yaml').read_text()
NONDETERMINISTIC = (Path(__file__).resolve().parent / 'fixtures/machines/nondeterministic_contains_one.yaml').read_text()


def grouped_source(source):
    data = yaml.safe_load(source)
    groups = {}
    for transition in data['transitions']:
        state = transition.pop('from')
        groups.setdefault(state, []).append(transition)
    data['transitions'] = groups
    return yaml.safe_dump(data, sort_keys=False)


class MachineTests(unittest.TestCase):
    def assert_invalid(self, source, message):
        with self.assertRaises(DefinitionError) as caught:
            parse_definition(source)
        self.assertIn(message, str(caught.exception))
        self.assertTrue(all(d.line >= 1 and d.column >= 1 for d in caught.exception.diagnostics))
        return caught.exception

    def test_grouped_transitions_render_and_run_like_flat_transitions(self):
        flat, _ = parse_definition(SOURCE)
        grouped, warnings = parse_definition(grouped_source(SOURCE))
        self.assertEqual(warnings, [])
        self.assertEqual(grouped.transitions, flat.transitions)
        self.assertEqual(machine_diagram(grouped).source, machine_diagram(flat).source)
        self.assertEqual(simulate(grouped, ['abba', '']), simulate(flat, ['abba', '']))

    def test_grouped_flow_mapping_and_optional_from(self):
        prefix = SOURCE[:SOURCE.index('transitions:')]
        source = prefix + 'transitions: {copy: [{from: copy, tapes: [[_, _, S], [_, _, S]], to: accept}]}\n'
        definition, _ = parse_definition(source)
        self.assertEqual(simulate(definition, ['', ''])['status'], 'ACCEPT')
        self.assert_invalid(source.replace('from: copy', 'from: accept'), "from must match outer state 'copy'")

    def test_grouped_nondeterministic_rules(self):
        definition, _ = parse_definition(grouped_source(NONDETERMINISTIC))
        self.assertEqual(simulate(definition, ['00100'])['status'], 'ACCEPT')
        self.assert_invalid(grouped_source(NONDETERMINISTIC).replace('model: nondeterministic', 'model: deterministic'),
                            'Duplicate rule')

    def test_grouped_unknown_empty_state_and_missing_fields(self):
        prefix = SOURCE[:SOURCE.index('transitions:')]
        self.assert_invalid(prefix + 'transitions: {typo: []}\n', "Unknown state 'typo'")
        for field in ('tapes', 'to'):
            with self.subTest(field=field):
                data = yaml.safe_load(grouped_source(SOURCE))
                del data['transitions']['copy'][0][field]
                self.assert_invalid(yaml.safe_dump(data), f'transitions.copy.0.{field}: Field required')
        self.assert_invalid(prefix + 'transitions: {copy: [{tapes: [[a, a, UP], [_, a, R]], to: copy}]}\n',
                            "'L', 'R' or 'S'")
        self.assert_invalid(prefix + 'transitions: {copy: {}, accept: []}\n', 'valid list')

    def test_grouped_empty_mapping_is_valid(self):
        definition, _ = parse_definition(SOURCE[:SOURCE.index('transitions:')] + 'transitions: {}\n')
        self.assertEqual(definition.transitions, [])
        self.assertEqual(simulate(definition, ['', ''])['status'], 'HALT')

    def test_missing_machine_fields_are_rejected(self):
        data = yaml.safe_load(SOURCE)
        for field in ('name', 'model', 'tapes', 'blank', 'input_alphabet',
                      'tape_alphabet', 'states', 'start', 'accept', 'reject', 'transitions'):
            with self.subTest(field=field):
                incomplete = {key: value for key, value in data.items() if key != field}
                error = self.assert_invalid(yaml.safe_dump(incomplete), f'{field}: Field required')
                self.assertEqual(len(error.diagnostics), 1)

    def test_missing_transition_fields_are_rejected(self):
        for field in ('from', 'tapes', 'to'):
            with self.subTest(field=field):
                data = yaml.safe_load(SOURCE)
                del data['transitions'][0][field]
                self.assert_invalid(yaml.safe_dump(data), f'transitions.0.{field}: Field required')

    def test_inputs_are_optional_and_empty_sets_are_valid(self):
        data = yaml.safe_load(SOURCE)
        del data['inputs']
        data.update(accept=[], reject=[], transitions=[])
        definition, _ = parse_definition(yaml.safe_dump(data))
        self.assertIsNone(definition.inputs)
        self.assertEqual(definition.accept, [])
        self.assertEqual(definition.reject, [])
        self.assertEqual(simulate(definition)['status'], 'HALT')

    def test_copy_and_empty_input(self):
        definition, warnings = parse_definition(SOURCE)
        self.assertEqual(warnings, [])
        for value in ('', 'a', 'abba', 'baaba'):
            machine = definition.create_machine([value, ''])
            self.assertEqual(machine.run(), 'ACCEPT')
            for tape in machine.tapes:
                self.assertEqual(''.join(tape.cells.get(i, '_') for i in range(len(value))), value)

    def test_single_tape_definition_runs(self):
        definition, warnings = parse_definition(SINGLE)
        self.assertEqual(definition.tapes, 1)
        self.assertEqual(warnings, [])
        for value, expected in [('101', 'ACCEPT'), ('0', 'REJECT'), ('', 'REJECT')]:
            self.assertEqual(simulate(definition, [value])['status'], expected)

    def test_nondeterministic_branches_accept_if_any_branch_accepts(self):
        definition, warnings = parse_definition(NONDETERMINISTIC)
        self.assertEqual(warnings, [])
        self.assertEqual(definition.model, 'nondeterministic')
        for value in ('1', '00100', '0001', '01011'):
            result = simulate(definition, [value])
            self.assertEqual(result['status'], 'ACCEPT')
            self.assertEqual(result['frames'][-1]['state'], 'accept')
        for value in ('', '0', '000'):
            self.assertEqual(simulate(definition, [value])['status'], 'REJECT')
        with self.assertRaisesRegex(ValueError, '[Nn]ondeterministic'):
            definition.create_machine()

    def test_nondeterministic_depth_limit_reports_running(self):
        definition, _ = parse_definition(NONDETERMINISTIC)
        result = simulate(definition, ['00100'], max_steps=1)
        self.assertEqual(result['status'], 'RUNNING')

    def test_duplicate_rules_do_not_silently_override(self):
        self.assert_invalid(SOURCE + '  - {from: copy, tapes: [[a, a, S], [_, a, S]], to: accept}\n', 'Duplicate rule')

    def test_nondeterministic_rules_with_same_read_tuple_are_valid(self):
        self.assertEqual(parse_definition(NONDETERMINISTIC)[0].model, 'nondeterministic')
        self.assert_invalid(NONDETERMINISTIC.replace('model: nondeterministic', 'model: deterministic'), 'Duplicate rule')

    def test_duplicate_yaml_keys(self):
        self.assert_invalid(SOURCE + 'tapes: 3\n', 'Duplicate key')

    def test_invalid_fields_and_locations(self):
        error = self.assert_invalid(SOURCE.replace('to: accept', 'to: typo'), 'Unknown state')
        self.assertEqual(error.diagnostics[0].line, 18)
        self.assert_invalid(SOURCE.replace('[_, a, R]', '[_, a]'), 'Field required')
        self.assert_invalid(SOURCE.replace('[_, a, R]', '[_, a, UP]'), "'L', 'R' or 'S'")
        self.assert_invalid(SOURCE.replace('[a, a, R]', '[a, z, R]'), 'Unknown tape symbol')
        self.assert_invalid(SOURCE.replace('tapes: 2', 'tapes: "2"'), 'integer')
        self.assert_invalid(SOURCE.replace('reject: []', 'reject: [accept]'), 'disjoint')
        self.assert_invalid(SOURCE.replace('from: copy', 'from: accept'), 'outgoing transitions')

    def test_trace_includes_initial_and_final_configurations(self):
        definition, _ = parse_definition(SOURCE)
        result = simulate(definition)
        self.assertEqual(result['status'], 'ACCEPT')
        self.assertEqual([f['step'] for f in result['frames']], list(range(6)))
        self.assertEqual(result['frames'][0]['tapes'][1]['head'], 0)
        self.assertEqual(result['frames'][-1]['state'], 'accept')

    def test_limit_halt_and_terminal_start(self):
        definition, _ = parse_definition(SOURCE)
        self.assertEqual(simulate(definition, max_steps=2)['status'], 'RUNNING')
        prefix = SOURCE[:SOURCE.index('transitions:')]
        halted, _ = parse_definition(prefix + 'transitions: []\n')
        self.assertEqual(simulate(halted)['status'], 'HALT')
        accepted, _ = parse_definition(prefix.replace('start: copy', 'start: accept') + 'transitions: []\n')
        self.assertEqual(simulate(accepted)['status'], 'ACCEPT')
        self.assertEqual(len(simulate(accepted)['frames']), 1)

    def test_alphabet_and_input_validation(self):
        self.assert_invalid(SOURCE.replace('tape_alphabet: [a, b, _]', 'tape_alphabet: [a, _]'), 'subset')
        self.assert_invalid(SOURCE.replace('inputs: [abba, ""]', 'inputs: [abba]'), 'needs 2 strings')
        self.assert_invalid(SOURCE.replace('inputs: [abba, ""]', 'inputs: [xyz, ""]'), 'outside input_alphabet')
        definition, _ = parse_definition(SOURCE)
        with self.assertRaises(ValueError):
            simulate(definition, ['xyz', ''])

    def test_state_groups_are_optional_clusters(self):
        ungrouped, _ = parse_definition(SOURCE)
        self.assertEqual(ungrouped.groups, {})
        ungrouped_dot = machine_diagram(ungrouped).source
        self.assertNotIn('subgraph', ungrouped_dot)
        self.assertIn('layout=nop2', ungrouped_dot)
        source = (Path(__file__).parents[2] / 'data/examples/machines/state_groups.yaml').read_text()
        definition, warnings = parse_definition(source)
        self.assertEqual(warnings, [])
        self.assertEqual(list(definition.groups), ['Read', 'Halt'])
        dot = machine_diagram(definition).source
        self.assertIn('subgraph cluster_0', dot)
        self.assertIn('id=group_0', dot)
        self.assertIn('label=<Read>', dot)
        self.assertIn('subgraph cluster_1', dot)
        self.assert_invalid(source.replace('Read: [scan, step]', 'Read: [scan, missing]'), "Unknown state 'missing'")
        self.assert_invalid(source.replace('Halt: [accept, reject]', 'Halt: [accept, step]'), "already in group 'Read'")
        self.assert_invalid(source.replace('Read: [scan, step]', 'Read: [scan, scan]'), 'listed more than once')
        self.assert_invalid(source.replace('Read: [scan, step]', 'Read: []'), 'at least 1')

    def test_layout_is_compact_and_separates_tags(self):
        source = (Path(__file__).parents[2] / 'data/examples/machines/binary_counter.yaml').read_text()
        definition, _ = parse_definition(source)
        dot = machine_diagram(definition).source
        self.assertEqual(dot, machine_diagram(definition).source)   # deterministic
        width, height = map(float, dot.split('bb="0,0,')[1].split('"')[0].split(','))
        self.assertLess(max(width, height) / min(width, height), 6)
        self.assertEqual(dot.count('lp='), dot.count('->') - 1)

    def bundles_layout(self):
        """Layout of a module whose states all fan out to one hub and in from another."""
        import tm_builder.diagram as diagram
        states = [f'q{i}' for i in range(8)] + ['hub', 'out', 'done']
        rules = [{'from': f'q{i}', 'tapes': [['1', '1', 'R']], 'to': f'q{i + 1}'} for i in range(7)]
        rules += [{'from': f'q{i}', 'tapes': [['0', '0', 'R']], 'to': 'out'} for i in range(8)]
        rules += [{'from': 'hub', 'tapes': [['1', '1', 'R']], 'to': s} for s in states[:8]]
        rules += [{'from': 'out', 'tapes': [['_', '_', 'S']], 'to': 'done'}, {'from': 'q7', 'tapes': [['_', '_', 'S']], 'to': 'hub'}]
        source = yaml.safe_dump({'name': 'Bundles', 'model': 'nondeterministic', 'tapes': 1, 'blank': '_', 'input_alphabet': ['0', '1'],
                                 'tape_alphabet': ['0', '1', '_'], 'states': states, 'start': 'q0',
                                 'accept': ['done'], 'reject': [], 'groups': {'Chain': states[:8]}, 'transitions': rules})
        definition, _ = parse_definition(source)
        captured = []
        original = diagram.build_layout
        try:
            diagram.build_layout = lambda *args: captured.append(original(*args)) or captured[-1]
            machine_diagram(definition)
        finally:
            diagram.build_layout = original
        layout = captured[-1]
        pieces = []     # (axis, position across, start, end, edge) of every straight wire piece
        for edge, points in layout.wires.items():
            for p, q in zip(points, points[1:]):
                axis = 0 if abs(p[1] - q[1]) < 1e-6 else 1
                pieces.append((axis, p[1 - axis], min(p[axis], q[axis]), max(p[axis], q[axis]), edge))
        return layout, pieces

    def test_wires_to_different_states_never_share_a_segment(self):
        _, pieces = self.bundles_layout()
        for k, a in enumerate(pieces):
            for b in pieces[k + 1:]:
                if a[0] == b[0] and abs(a[1] - b[1]) < 0.01 and a[4][1] != b[4][1]:
                    self.assertLessEqual(min(a[3], b[3]) - max(a[2], b[2]), 1.0, (a, b))

    def test_wires_sharing_a_lane_into_a_state_share_its_arrowhead(self):
        layout, pieces = self.bundles_layout()
        ends = {edge: points[-1] for edge, points in layout.wires.items()}
        for k, a in enumerate(pieces):
            for b in pieces[k + 1:]:
                if (a[4] != b[4] and a[4][1] == b[4][1] and a[0] == b[0] and abs(a[1] - b[1]) < 0.01
                        and min(a[3], b[3]) - max(a[2], b[2]) > 1.0):
                    self.assertEqual(ends[a[4]], ends[b[4]], (a[4], b[4]))

    def test_wires_keep_their_distance_from_each_other_and_module_borders(self):
        from tm_builder.layout import BORDER_GAP, WIRE_GAP
        layout, pieces = self.bundles_layout()
        for k, a in enumerate(pieces):
            for b in pieces[k + 1:]:
                if a[0] != b[0] or a[4] == b[4] or min(a[3], b[3]) - max(a[2], b[2]) <= 0.5:
                    continue
                distance = abs(a[1] - b[1])
                if distance < 0.01 and a[4][1] == b[4][1]:
                    continue        # wires into the same state may share a lane
                self.assertGreaterEqual(distance, WIRE_GAP - 0.01, (a, b))
        for _, x0, y0, x1, y1, *_ in layout.boxes:
            for axis, at, lo, hi, edge in pieces:
                borders = ((y0, x0, x1), (y1, x0, x1)) if axis == 0 else ((x0, y0, y1), (x1, y0, y1))
                for border, start, end in borders:
                    if min(hi, end) - max(lo, start) > 0.5:
                        self.assertGreaterEqual(abs(at - border), BORDER_GAP - 0.01, edge)

    def test_module_looks_the_same_in_the_full_diagram_and_in_its_own_view(self):
        from unittest.mock import patch
        from tm_builder import diagram
        source = (Path(__file__).parents[2] / 'data/examples/machines/state_groups.yaml').read_text()
        definition, _ = parse_definition(source)
        layouts = []
        original = diagram._layout
        with patch.object(diagram, '_layout', side_effect=lambda *args: layouts.append(original(*args)) or layouts[-1]):
            machine_diagram(definition)
            full = layouts[-1]
            for name, members in definition.groups.items():
                machine_diagram(definition, focus=name)
                own = layouts[-1]
                box = {b[0]: b for b in full.boxes}[name]
                own_box = {b[0]: b for b in own.boxes}[name]
                self.assertAlmostEqual(box[3] - box[1], own_box[3] - own_box[1], places=3)
                self.assertAlmostEqual(box[4] - box[2], own_box[4] - own_box[2], places=3)
                for state in members:
                    for k in (0, 1):
                        self.assertAlmostEqual(full.nodes[state][k] - box[1 + k], own.nodes[state][k] - own_box[1 + k], places=3)
                    self.assertEqual(full.nodes[state][2:], own.nodes[state][2:])

    def test_branching_module_lays_paths_out_as_rows(self):
        from tm_builder.layout import _path_rows
        main = [f'a{i}' for i in range(7)]
        side = ['b0', 'b1']
        members = main + side
        directed = {s: [] for s in members}
        for x, y in list(zip(main, main[1:])) + [('a1', 'b0'), ('b0', 'b1'), ('b1', 'a5')]:
            directed[x].append(y)
        internal = {s: [] for s in members}
        for x, targets in directed.items():
            for y in targets:
                internal[x].append(y)
                internal[y].append(x)
        options = _path_rows(members, internal, directed, ['a0'], 92.0, 86.0)
        shape, cells = next(option for option in options if option[0][1] == 7)
        self.assertEqual([cells[s] for s in main], [(0, c) for c in range(7)])
        rows = {cells[s][0] for s in side}
        self.assertEqual(len(rows), 1)
        self.assertNotEqual(rows, {0})
        columns = [cells[s][1] for s in side]
        self.assertEqual(columns, list(range(columns[0], columns[0] + 2)))

    def test_legend_only_for_numbered_connections(self):
        from tm_builder.diagram import edge_legend
        copy, _ = parse_definition(SOURCE)
        self.assertEqual(edge_legend(copy), {'numbered': False, 'entries': []})
        mt = (Path(__file__).parents[2] / 'data/examples/machines/binary_counter.yaml').read_text()
        definition, _ = parse_definition(mt)
        legend = edge_legend(definition)
        if legend['numbered']:
            self.assertIn('id=legend', machine_diagram(definition, legend=True).source)
            self.assertNotIn('id=legend', machine_diagram(definition).source)
        numbered = machine_diagram(definition, labels='numbers', legend=True).source
        self.assertIn('id=legend', numbered)

    def test_modules_collapse_focus_and_auto_sections(self):
        import yaml
        from tm_builder.diagram import module_names, view_legend
        from tm_builder.modules import effective_modules
        data = yaml.safe_load(SOURCE)
        data['groups'] = {'Scan': list(parse_definition(SOURCE)[0].states[:2])}
        definition, _ = parse_definition(yaml.safe_dump(data, sort_keys=False))
        self.assertEqual([m['name'] for m in module_names(definition)], ['Scan'])
        overview = machine_diagram(definition, collapsed=['Scan']).source
        self.assertIn('id=module_0', overview)
        self.assertNotIn('cluster_0', overview)
        expanded = machine_diagram(definition).source
        self.assertIn('id=group_0', expanded)
        self.assertEqual(view_legend(definition, ['Scan'])['numbered'], 'link_1' in overview or 'id=link_' in overview)
        focus = machine_diagram(definition, focus='Scan', legend=True).source
        self.assertIn('id=group_0', focus)
        with self.assertRaises(ValueError):
            machine_diagram(definition, focus='Nope')
        small, _ = parse_definition(SOURCE)
        self.assertEqual(effective_modules(small), [])

    def test_graph_uses_definition_with_safe_node_ids(self):
        definition, _ = parse_definition(SOURCE.replace('copy', 'copy:scan'))
        dot = machine_diagram(definition).source
        self.assertIn('label="copy:scan"', dot)
        self.assertIn('state_0 -> state_1', dot)
        self.assertIn('id=state_0', dot)

    def test_repeated_diagrams_reuse_the_layout(self):
        from unittest.mock import patch
        from tm_builder import diagram
        definition, _ = parse_definition(SOURCE)
        with patch.object(diagram, 'build_layout', side_effect=diagram.build_layout) as build:
            view = machine_diagram(definition, labels='numbers').source
            exported = machine_diagram(definition, labels='numbers', legend=True).source
            self.assertEqual(machine_diagram(definition, labels='numbers').source, view)
        self.assertEqual(build.call_count, 1)
        self.assertIn('id=legend', exported)
        self.assertNotIn('id=legend', view)   # the legend does not leak into the cached layout


    def test_transition_texts_keep_clear_of_everything_else(self):
        for name in ('dense_groups', 'dense_modules', 'dense_grid'):
            with self.subTest(name):
                self.check_texts_clear(name)

    def check_texts_clear(self, name):
        from tm_builder.diagram import _layout, _module_shapes, _prepare, build_view
        definition, _ = parse_definition((Path(__file__).resolve().parent / f'fixtures/machines/{name}.yaml').read_text())
        view = build_view(definition)
        spec = _prepare(definition, 'auto', view)[0]
        layout = _layout(spec, _module_shapes(definition, 'auto', [m.name for _, m in view.expanded]))
        overlap = lambda a, b: a[0] < b[2] and a[2] > b[0] and a[1] < b[3] and a[3] > b[1]
        boxes = {edge: (x - spec.tag_size[edge][0] / 2, y - spec.tag_size[edge][1] / 2,
                        x + spec.tag_size[edge][0] / 2, y + spec.tag_size[edge][1] / 2) for edge, (x, y) in layout.tags.items()}
        self.assertEqual(len(boxes), len(spec.edges))      # every transition is written out, none numbered
        for edge, box in boxes.items():
            self.assertGreaterEqual(min(box), 0)
            self.assertLessEqual(box[2], layout.width)
            self.assertLessEqual(box[3], layout.height)
            for state, (x, y, r, _) in layout.nodes.items():
                near = (max(box[0] - x, 0, x - box[2]) ** 2 + max(box[1] - y, 0, y - box[3]) ** 2) ** 0.5
                self.assertGreaterEqual(near, r, (edge, state))
            for name, x0, y0, x1, y1, _, _ in layout.boxes:
                for side in ((x0 - 2, y0 - 2, x1 + 2, y0 + 2), (x0 - 2, y1 - 2, x1 + 2, y1 + 2),
                             (x0 - 2, y0 - 2, x0 + 2, y1 + 2), (x1 - 2, y0 - 2, x1 + 2, y1 + 2)):
                    self.assertFalse(overlap(box, side), (edge, name))
            for other, points in layout.wires.items():
                if other != edge:
                    for p, q in zip(points, points[1:]):
                        self.assertFalse(overlap(box, (min(p[0], q[0]), min(p[1], q[1]), max(p[0], q[0]), max(p[1], q[1]))),
                                         (edge, other))
            for other, rect in boxes.items():
                if other != edge:
                    self.assertFalse(overlap(box, rect), (edge, other))


if __name__ == '__main__':
    unittest.main()
