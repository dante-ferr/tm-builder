"""Visual edits must produce valid YAML without losing concurrent file changes."""
from pathlib import Path
from http.client import HTTPConnection
import json
import os
import subprocess
import threading
import tempfile
import unittest

from unittest.mock import patch

import yaml

from tm_builder.definition import parse_definition
from tm_builder.designer import DiagramSource, create_server
from tm_builder.editing import edit_yaml
from tm_builder.workspace import _run_editor, documents_directory, install_editor_extension, open_in_editor, workspace_path

SOURCE = (Path(__file__).parent / 'fixtures/machines/copy.yaml').read_text()


class EditingTests(unittest.TestCase):
    def test_edit_keeps_positions_with_a_byte_order_mark_and_non_ascii_text(self):
        source = '\ufeff# contagem é útil 😀\n' + SOURCE
        updated = edit_yaml(source, {'name': 'cópia'})
        self.assertTrue(updated.startswith('\ufeff# contagem é útil 😀\n'))
        expected = yaml.safe_load(source)
        expected['name'] = 'cópia'
        self.assertEqual(yaml.safe_load(updated), expected)

    def test_open_in_editor_uses_the_associated_app_or_code(self):
        workspace = Path('/tmp/TM Builder.code-workspace')
        with patch('tm_builder.workspace.ensure_workspace'), \
             patch('tm_builder.workspace.ensure_vscode_workspace', return_value=workspace), \
             patch('tm_builder.workspace._open_with_default_app') as default, \
             patch.dict('os.environ', {}, clear=False):
            os.environ.pop('CODE', None)
            open_in_editor()
        default.assert_called_once_with(workspace)
        with patch('tm_builder.workspace.ensure_workspace'), \
             patch('tm_builder.workspace.ensure_vscode_workspace', return_value=workspace), \
             patch('tm_builder.workspace._open_with_default_app', side_effect=OSError('no association')), \
             patch('tm_builder.workspace._editor_command', return_value=None), \
             patch.dict('os.environ', {}, clear=False):
            os.environ.pop('CODE', None)
            with self.assertRaisesRegex(RuntimeError, 'set CODE'):
                open_in_editor()
        with patch('tm_builder.workspace.ensure_workspace'), \
             patch('tm_builder.workspace.ensure_vscode_workspace', return_value=workspace), \
             patch('tm_builder.workspace._launch') as launch, \
             patch.dict('os.environ', {'CODE': 'cursor'}):
            with patch('tm_builder.workspace.shutil.which', return_value='/usr/bin/cursor'):
                open_in_editor()
        launch.assert_called_once_with(['/usr/bin/cursor', str(workspace)])

    def test_optional_extension_install_skips_a_missing_windows_cli(self):
        with patch('tm_builder.workspace.shutil.which', return_value=None), \
             patch('tm_builder.workspace.sys.platform', 'win32'), \
             patch('tm_builder.workspace._package_editor_extension') as package, \
             patch('tm_builder.workspace._run_editor') as run:
            install_editor_extension('code', optional=True, package=True)
        package.assert_not_called()
        run.assert_not_called()

    def test_windows_cmd_editor_runs_through_cmd(self):
        with patch('tm_builder.workspace.sys.platform', 'win32'), \
             patch('tm_builder.workspace.subprocess.run',
                   return_value=subprocess.CompletedProcess([], 0)) as run:
            _run_editor([r'C:\Program Files\Microsoft VS Code\bin\code.cmd', '--version'], check=True)
        self.assertEqual(run.call_args.args[0][:3], ['cmd', '/d', '/c'])

    def test_workspace_override_and_translated_documents_folder(self):
        with tempfile.TemporaryDirectory() as directory:
            chosen = Path(directory) / "machines"
            with patch.dict(os.environ, {"TM_BUILDER_WORKSPACE": str(chosen)}):
                self.assertEqual(workspace_path(), chosen.resolve())
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory)
            (config / "user-dirs.dirs").write_text(
                '# comment\nXDG_DESKTOP_DIR="$HOME/Desktop"\nXDG_DOCUMENTS_DIR="$HOME/Documentos"\n',
                encoding="utf-8")
            with patch.dict(os.environ, {"XDG_CONFIG_HOME": str(config)}, clear=False), \
                 patch("tm_builder.workspace.sys.platform", "linux"):
                os.environ.pop("TM_BUILDER_WORKSPACE", None)
                os.environ.pop("XDG_DOCUMENTS_DIR", None)
                self.assertEqual(documents_directory(), Path.home() / "Documentos")
                self.assertEqual(workspace_path(), (Path.home() / "Documentos" / "TM Builder").resolve())
        with patch("tm_builder.workspace.sys.platform", "win32"), \
             patch("tm_builder.workspace._windows_documents", return_value=Path("/Users/me/Documentos")), \
             patch.dict(os.environ, {}, clear=False):
            os.environ.pop("TM_BUILDER_WORKSPACE", None)
            self.assertEqual(workspace_path(), Path("/Users/me/Documentos/TM Builder").resolve())
    def test_only_changed_fields_are_replaced(self):
        source = '# My machine\n' + SOURCE + '\n# Keep my notes\n'
        result = edit_yaml(source, {'name': 'Visual copy'})
        self.assertEqual(result, source.replace('Two-tape copy', 'Visual copy'))
        self.assertEqual(parse_definition(result)[0].name, 'Visual copy')

    def test_multitape_rule_round_trip_and_grouped_syntax(self):
        definition, _ = parse_definition(SOURCE)
        rules = definition.model_dump(by_alias=True, mode='json')['transitions']
        # Exercise all bundled YAML styles, including grouped transitions.
        for machine in (Path(__file__).parents[2] / 'data/examples/machines').glob('*.yaml'):
            with self.subTest(machine=machine.name):
                text = machine.read_text()
                d, _ = parse_definition(text)
                transitions = d.model_dump(by_alias=True, mode='json')['transitions']
                updated = edit_yaml(text, {'transitions': transitions[:-1]})
                self.assertEqual(len(parse_definition(updated)[0].transitions), max(0, len(transitions) - 1))
                self.assertEqual(type(yaml.safe_load(text)['transitions']), type(yaml.safe_load(updated)['transitions']))
        rules[0]['tapes'][0][2] = 'S'
        result = edit_yaml(SOURCE, {'transitions': rules})
        self.assertEqual(parse_definition(result)[0].transitions[0].tapes[0][2], 'S')

    def test_group_edits_keep_compact_lists_and_other_fields(self):
        source = (Path(__file__).parents[2] / 'data/examples/machines/state_groups.yaml').read_text()
        renamed = edit_yaml(source, {'name': 'Renamed groups'})
        self.assertIn('Read: [scan, step]', renamed)
        self.assertIn('Halt: [accept, reject]', renamed)
        moved = edit_yaml(source, {'groups': {'Scan': ['scan', 'step', 'accept'], 'Halt': ['reject']}})
        self.assertIn('Scan: [scan, step, accept]', moved)
        self.assertEqual(parse_definition(moved)[0].groups['Halt'], ['reject'])
        self.assertIn('# Optional groups', moved)

    def test_invalid_edits_do_not_write(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'copy.yaml'
            path.write_text(SOURCE)
            source = DiagramSource(path)
            for changes in ({'start': 'typo'}, {'tapes': 1}, {'accept': ['copy']}, {'unknown': 1}, None):
                with self.subTest(changes=changes), self.assertRaises(ValueError):
                    source.edit({'revision': source.snapshot()['revision'], 'changes': changes})
                self.assertEqual(path.read_text(), SOURCE)

    def test_saves_and_rejects_stale_edits(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'copy.yaml'
            path.write_text(SOURCE)
            path.chmod(0o640)
            source = DiagramSource(path)
            initial = source.snapshot()
            updated = source.edit({'revision': initial['revision'], 'changes': {'name': 'Saved in UI'}})
            self.assertEqual(updated['name'], 'Saved in UI')
            self.assertEqual(updated['source'], path.read_text())
            self.assertEqual(path.stat().st_mode & 0o777, 0o640)
            self.assertEqual(updated['definition']['transitions'][0]['from'], 'copy')
            with self.assertRaisesRegex(ValueError, 'Machine changed'):
                source.edit({'revision': initial['revision'], 'changes': {'name': 'Stale'}})
            path.write_text(SOURCE.replace('Two-tape copy', 'External edit'))
            with self.assertRaisesRegex(ValueError, 'Machine changed'):
                source.edit({'revision': updated['revision'], 'changes': {'name': 'Overwrite'}})
            self.assertIn('External edit', path.read_text())

    def test_live_buffers_and_imports(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'copy.yaml'
            path.write_text(SOURCE)
            source = DiagramSource(path)
            source.update_buffer(str(path), SOURCE.replace('Two-tape copy', 'Unsaved'))
            with self.assertRaisesRegex(ValueError, 'Save your VS Code'):
                source.edit({'revision': source.snapshot()['revision'], 'changes': {'name': 'UI'}})
            self.assertEqual(path.read_text(), SOURCE)
            source.select(source=SOURCE, filename='import.yaml')
            result = source.edit({'revision': source.snapshot()['revision'], 'changes': {'name': 'Imported edit'}})
            self.assertEqual(result['mode'], 'Imported file')
            self.assertEqual(result['name'], 'Imported edit')
            self.assertEqual(path.read_text(), SOURCE)

    def test_state_rename_updates_references(self):
        definition, _ = parse_definition(SOURCE)
        data = definition.model_dump(by_alias=True, mode='json', exclude_none=True)
        data['states'] = ['run' if s == 'copy' else s for s in data['states']]
        data['start'] = 'run'
        for r in data['transitions']:
            r['from'] = 'run' if r['from'] == 'copy' else r['from']
            r['to'] = 'run' if r['to'] == 'copy' else r['to']
        updated, _ = parse_definition(edit_yaml(SOURCE, data))
        self.assertEqual(updated.start, 'run')
        self.assertNotIn('copy', updated.states)
        self.assertTrue(all(r.source == 'run' for r in updated.transitions))

    def test_http_edits_validate_revisions_and_origin(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'copy.yaml'
            path.write_text(SOURCE)
            server = create_server(path, port=0, workspace=Path(directory))
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            connection = HTTPConnection('127.0.0.1', server.server_port)
            def request(route, data=None, origin=None):
                headers = {'Content-Type': 'application/json'}
                if origin:
                    headers['Origin'] = origin
                connection.request('POST' if data is not None else 'GET', route,
                                   json.dumps(data) if data is not None else None, headers)
                response = connection.getresponse()
                return response.status, json.loads(response.read())
            try:
                _, current = request('/api/diagram')
                edit = {'revision': current['revision'], 'changes': {'name': 'From HTTP'}}
                self.assertEqual(request('/api/edit', edit, 'https://example.com')[0], 403)
                self.assertEqual(path.read_text(), SOURCE)
                status, updated = request('/api/edit', edit)
                self.assertEqual(status, 200)
                self.assertEqual(updated['name'], 'From HTTP')
                self.assertIn('From HTTP', path.read_text())
                self.assertEqual(request('/api/edit', edit)[0], 400)
                self.assertEqual(request('/api/simulate', {'revision': current['revision']})[0], 400)
                invalid = {'revision': updated['revision'], 'changes': {'start': 'unknown'}}
                self.assertEqual(request('/api/edit', invalid)[0], 400)
                self.assertEqual(request('/api/diagram')[1]['revision'], updated['revision'])
                status, undone = request('/api/history', {'revision': updated['revision'], 'direction': 'undo'})
                self.assertEqual(status, 200)
                self.assertEqual(path.read_text(), SOURCE)
                self.assertTrue(undone['can_redo'])
                self.assertEqual(request('/api/history', {'revision': updated['revision'], 'direction': 'redo'})[0], 400)
                status, redone = request('/api/history', {'revision': undone['revision'], 'direction': 'redo'})
                self.assertEqual(status, 200)
                self.assertEqual(redone['source'], updated['source'])
                self.assertEqual(request('/api/create', {'name': 'New', 'filename': '../escape.yaml'})[0], 400)
                status, created = request('/api/create', {'name': 'New', 'filename': 'new.yaml'})
                self.assertEqual(status, 200)
                self.assertEqual(created['name'], 'New')
                self.assertFalse(created['can_undo'])
                self.assertTrue((Path(directory) / 'machines/new.yaml').is_file())
                self.assertEqual(request('/api/create', {'name': 'Overwrite', 'filename': 'new.yaml'})[0], 400)
                with patch('tm_builder.designer.open_in_editor') as opened:
                    status, body = request('/api/open-workspace', {})
                self.assertEqual(status, 200)
                self.assertEqual(body, {'opened': True})
                opened.assert_called_once()
            finally:
                connection.close()
                server.shutdown()
                server.server_close()
                thread.join()

    def test_undo_and_redo_restore_exact_yaml_and_save_to_disk(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'machine.yaml'
            path.write_text(SOURCE)
            source = DiagramSource(path)
            initial = source.snapshot()
            self.assertFalse(initial['can_undo'])
            edited = source.edit({'revision': initial['revision'], 'changes': {'name': 'Changed'}})
            self.assertTrue(edited['can_undo'])
            self.assertFalse(edited['can_redo'])
            undone = source.history({'revision': edited['revision'], 'direction': 'undo'})
            self.assertEqual(path.read_text(), SOURCE)
            self.assertEqual(undone['revision'], initial['revision'])
            self.assertTrue(undone['can_redo'])
            redone = source.history({'revision': undone['revision'], 'direction': 'redo'})
            self.assertEqual(path.read_text(), edited['source'])
            self.assertEqual(redone['revision'], edited['revision'])

    def test_history_does_not_overwrite_external_edits_or_cross_selection(self):
        source = DiagramSource()
        source.select(source=SOURCE, filename='import.yaml')
        edited = source.edit({'revision': source.snapshot()['revision'], 'changes': {'name': 'First'}})
        source.history({'revision': edited['revision'], 'direction': 'undo'})
        source.edit({'revision': source.snapshot()['revision'], 'changes': {'name': 'New branch'}})
        self.assertFalse(source.snapshot()['can_redo'])
        source.select(source=SOURCE, filename='another.yaml')
        self.assertFalse(source.snapshot()['can_undo'])
        with self.assertRaisesRegex(ValueError, 'Nothing to undo'):
            source.history({'revision': source.snapshot()['revision'], 'direction': 'undo'})
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'machine.yaml'
            path.write_text(SOURCE)
            source.select(path)
            source.edit({'revision': source.snapshot()['revision'], 'changes': {'name': 'UI change'}})
            external = SOURCE.replace('Two-tape copy', 'External change')
            path.write_text(external)
            current = source.snapshot()
            self.assertFalse(current['can_undo'])
            with self.assertRaisesRegex(ValueError, 'outside the UI'):
                source.history({'revision': current['revision'], 'direction': 'undo'})
            self.assertEqual(path.read_text(), external)

    def test_create_machine_validates_filename_and_never_overwrites(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = DiagramSource()
            created = source.create({'name': 'My machine', 'filename': 'mine.yaml'}, root)
            path = root / 'machines/mine.yaml'
            definition, _ = parse_definition(path.read_text())
            self.assertEqual(definition.states, ['q0'])
            self.assertEqual(definition.start, 'q0')
            self.assertEqual(created['path'], str(path))
            self.assertFalse(created['can_undo'])
            for filename in ('mine.yaml', '../escape.yaml', '/tmp/escape.yaml', 'bad.txt', 'bad\\escape.yaml'):
                with self.subTest(filename=filename), self.assertRaises(ValueError):
                    source.create({'name': 'Overwrite', 'filename': filename}, root)
            self.assertEqual(parse_definition(path.read_text())[0].name, 'My machine')

    def test_alphabet_symbols_are_serialized_as_strings(self):
        # UI sends lists of strings; numeric and YAML-significant symbols stay strings.
        source = DiagramSource()
        text = (Path(__file__).parents[2] / 'data/examples/machines/halt.yaml').read_text()
        source.select(source=text, filename='halt.yaml')
        blank = source.snapshot()['definition']['blank']
        symbols = ['0', '1', "'", '"', ':', '#', ' ', '😀']
        symbols = [symbol for symbol in symbols if symbol != blank]
        result = source.edit({'revision': source.snapshot()['revision'], 'changes': {
            'input_alphabet': symbols, 'tape_alphabet': [*symbols, blank]}})
        self.assertEqual(yaml.safe_load(result['source'])['input_alphabet'], symbols)
        self.assertEqual(parse_definition(result['source'])[0].input_alphabet, symbols)
